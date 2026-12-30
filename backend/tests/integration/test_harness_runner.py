from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Request
from sqlalchemy import event, select
from test_teacher_agent_conversations import CONVERSATIONS, AppEnv, post_json

from app.db import AgentRun
from app.harness.runner import execute, run
from app.harness.runs import claim, recover, remote_control
from app.teacher_agent.contract import TeacherAgentError, TurnRequest
from app.teacher_agent.conversation import ActorContext, TeacherQueryEngine
from app.teacher_agent.planner import PlanRequest, QueryPlanner


@pytest.fixture
def queued(
    app_env: AppEnv,
) -> tuple[TeacherQueryEngine, ActorContext, str, TurnRequest]:
    app, clients, ids = app_env
    engine: TeacherQueryEngine = app.state.teacher_query_engine
    engine.planner = Mock(spec=QueryPlanner, mode="pi")
    response = post_json(clients["teacher"], CONVERSATIONS, {})
    assert response.status_code == 201
    conversation = str(response.json()["id"])
    actor = ActorContext(ids["teacher"], "teacher")
    request = TurnRequest.model_validate(
        {
            "expected_lock_version": 0,
            "input": {"mode": "natural_language", "message": "测试队列"},
        }
    )
    engine.queued_turn(
        actor, conversation, request, idempotency_key="test", enqueue=True
    )
    return engine, actor, conversation, request


Queued = tuple[TeacherQueryEngine, ActorContext, str, TurnRequest]


def test_queue_limit_and_replay(
    app_env: AppEnv, queued: Queued, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clients, _ = app_env
    engine, actor, conversation, request = queued
    monkeypatch.setenv("HARNESS_RUNNER", "1")
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUEUED_PER_USER", "1")
    monkeypatch.setenv("TEACHER_AGENT_TIMEOUT_SECONDS", "1")
    engine.queued_turn(
        actor, conversation, request, idempotency_key="test", enqueue=True
    )
    teacher = clients["teacher"]
    other = post_json(teacher, CONVERSATIONS, {}).json()["id"]
    response = post_json(
        teacher,
        f"{CONVERSATIONS}/{other}/turns",
        request.model_dump(mode="json"),
        "new",
    )
    assert response.status_code == 429, response.text
    assert int(response.headers["Retry-After"]) > 0
    with engine.sessions() as session:
        assert session.get(AgentRun, (actor.user_id, other, "new")) is None
    assert claim(engine.sessions)
    engine.queued_turn(actor, other, request, idempotency_key="new", enqueue=True)


@pytest.mark.parametrize(("total", "per_user", "accepted"), [(3, 4, 3), (8, 2, 4)])
def test_concurrent_admission(
    app_env: AppEnv,
    queued: Queued,
    monkeypatch: pytest.MonkeyPatch,
    total: int,
    per_user: int,
    accepted: int,
) -> None:
    _, clients, ids = app_env
    engine, actor, conversation, request = queued
    remote_control(engine.sessions, (actor.user_id, conversation, "test"), "stop", None)
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUEUED", str(total))
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUEUED_PER_USER", str(per_user))
    inputs = [
        (
            ActorContext(ids[role], role),
            str(post_json(clients[role], CONVERSATIONS, {}).json()["id"]),
        )
        for role in ("teacher", "manager")
        for _ in range(4)
    ]
    barrier = Barrier(len(inputs))

    def submit(item: tuple[ActorContext, str]) -> int:
        owner, cid = item
        barrier.wait(timeout=5)
        try:
            engine.queued_turn(owner, cid, request, idempotency_key="new", enqueue=True)
        except TeacherAgentError as error:
            return error.status_code
        return 200

    with ThreadPoolExecutor(max_workers=len(inputs)) as pool:
        statuses = list(pool.map(submit, inputs))
    assert sorted(statuses) == [200] * accepted + [429] * (len(inputs) - accepted)
    with engine.sessions() as session:
        waiting = session.scalars(
            select(AgentRun).where(AgentRun.status == "waiting")
        ).all()
        assert len(waiting) == accepted
        for role in ("teacher", "manager"):
            assert sum(row.user_id == ids[role] for row in waiting) <= per_user


def test_queue_expiry_and_polling(
    app_env: AppEnv, queued: Queued, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = app_env
    engine, actor, conversation, request = queued
    key = (actor.user_id, conversation, "test")
    remote_control(engine.sessions, key, "stop", None)
    monkeypatch.setenv("HARNESS_RUNNER", "1")
    monkeypatch.setenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("TEACHER_AGENT_TIMEOUT_SECONDS", "1")
    queries: list[str] = []

    def count_reads(
        _conn: object, _cursor: object, statement: str, *_args: object
    ) -> None:
        if "FROM agent_run" in statement:
            queries.append(statement)

    event.listen(app.state.engine, "before_cursor_execute", count_reads)
    try:
        response = post_json(
            clients["teacher"],
            f"{CONVERSATIONS}/{conversation}/turns",
            request.model_dump(mode="json"),
            "test",
        )
    finally:
        event.remove(app.state.engine, "before_cursor_execute", count_reads)
    assert len(queries) < 16
    assert (
        response.status_code == 503 and response.json()["code"] == "TURN_QUEUE_TIMEOUT"
    )
    assert claim(engine.sessions) is None
    with engine.sessions() as session:
        row = session.get_one(AgentRun, key)
        assert row.status == "failed" and row.request is None


def test_recovery_limit_and_manual_retry(queued: Queued) -> None:
    engine, actor, conversation, request = queued
    key = (actor.user_id, conversation, "test")
    stale = None
    for _ in range(4):
        stale = claim(engine.sessions)
        assert stale
        with engine.sessions.begin() as session:
            session.get_one(AgentRun, key).lease_until = "2000-01-01T00:00:00+00:00"
        recover(engine.sessions)
    assert stale and claim(engine.sessions) is None
    with engine.sessions() as session:
        failed = session.get_one(AgentRun, key)
        assert failed.status == "failed" and failed.request is None
        assert failed.recovery_count == 3
    engine.queued_turn(
        actor, conversation, request, idempotency_key="test", enqueue=True
    )
    fresh = claim(engine.sessions)
    assert fresh and fresh.recovery_count == 0
    execute(engine, stale)
    with engine.sessions.begin() as session:
        current = session.get_one(AgentRun, key)
        assert current.owner == fresh.owner
        current.lease_until = "2000-01-01T00:00:00+00:00"
    recover(engine.sessions)
    assert claim(engine.sessions)


def test_expired_wait_cannot_be_claimed_after_disconnect(queued: Queued) -> None:
    engine, actor, conversation, _ = queued
    key = (actor.user_id, conversation, "test")
    with engine.sessions.begin() as session:
        session.get_one(AgentRun, key).queue_deadline = "2000-01-01T00:00:00+00:00"
    assert claim(engine.sessions) is None
    recover(engine.sessions)
    with engine.sessions() as session:
        row = session.get_one(AgentRun, key)
        assert row.status == "failed" and row.queued_session is None


def test_execution_wait_survives_queue_timeout(
    app_env: AppEnv, queued: Queued, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clients, _ = app_env
    engine, actor, conversation, request = queued
    monkeypatch.setenv("HARNESS_RUNNER", "1")
    monkeypatch.setenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "0")
    monkeypatch.setenv("TEACHER_AGENT_TIMEOUT_SECONDS", "1")
    claimed = claim(engine.sessions)
    assert claimed
    response = post_json(
        clients["teacher"],
        f"{CONVERSATIONS}/{conversation}/turns",
        request.model_dump(mode="json"),
        "test",
    )
    assert response.status_code == 503
    assert response.json()["code"] == "PLANNER_UNAVAILABLE"
    key = (actor.user_id, conversation, "test")
    with engine.sessions() as session:
        row = session.get_one(AgentRun, key)
        assert row.owner == claimed.owner and row.request is not None
    assert remote_control(engine.sessions, key, "stop", None)["status"] == "cancelled"


def test_recovery_respects_waiting_limit(
    app_env: AppEnv, queued: Queued, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clients, _ = app_env
    engine, actor, conversation, request = queued
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUEUED", "1")
    assert claim(engine.sessions)
    other = post_json(clients["teacher"], CONVERSATIONS, {}).json()["id"]
    engine.queued_turn(actor, other, request, idempotency_key="new", enqueue=True)
    key = (actor.user_id, conversation, "test")
    with engine.sessions.begin() as session:
        session.get_one(AgentRun, key).lease_until = "2000-01-01T00:00:00+00:00"
    recover(engine.sessions)
    row = claim(engine.sessions)
    assert row and row.conversation_id == other
    assert claim(engine.sessions) is None
    with engine.sessions() as session:
        assert session.get_one(AgentRun, key).status == "failed"


def test_claim_recovery_and_stop(queued: Queued) -> None:
    engine, actor, conversation, _ = queued
    key = (actor.user_id, conversation, "test")
    barrier = Barrier(4)

    def compete() -> AgentRun | None:
        barrier.wait(timeout=5)
        return claim(engine.sessions)

    with ThreadPoolExecutor(max_workers=4) as pool:
        contenders = [pool.submit(compete) for _ in range(4)]
        (first,) = [row for task in contenders if (row := task.result()) is not None]
    with engine.sessions.begin() as session:
        session.get_one(AgentRun, key).lease_until = "2000-01-01T00:00:00+00:00"
    recover(engine.sessions, [first.owner])
    second = claim(engine.sessions)
    assert second is not None and second.owner != first.owner
    execute(engine, first)
    with engine.sessions() as session:
        assert session.get_one(AgentRun, key).owner == second.owner
    remote_control(engine.sessions, key, "stop", None)
    execute(engine, second)
    with engine.sessions() as session:
        assert session.get_one(AgentRun, key).status == "cancelled"


def test_runner_claims_and_settles_failure(
    queued: Queued, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, actor, conversation, _ = queued
    monkeypatch.setattr(
        engine, "submit_turn", Mock(side_effect=RuntimeError("test failure"))
    )
    stop = Event()
    thread = Thread(
        target=run, args=(engine.sessions, engine, stop), kwargs={"interval": 0.02}
    )
    thread.start()
    try:
        deadline = monotonic() + 5
        while monotonic() < deadline:
            with engine.sessions() as session:
                row = session.get_one(AgentRun, (actor.user_id, conversation, "test"))
                if row.status == "failed":
                    break
            sleep(0.02)
        else:
            raise AssertionError("runner did not settle failed turn")
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_runner_completes_queued_turn(
    app_env: AppEnv, queued: Queued, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clients, _ = app_env
    engine, actor, conversation, request = queued

    def answer(_request: PlanRequest, issue_token: Callable[[], str]) -> str:
        issue_token()
        return '{"kind":"answer","blocks":[{"type":"Text","text":"已收到"}]}'

    monkeypatch.setattr(engine.planner, "analyze", answer)
    monkeypatch.setenv("HARNESS_RUNNER", "1")
    monkeypatch.setattr(Request, "is_disconnected", AsyncMock(return_value=True))
    path = f"{CONVERSATIONS}/{conversation}/turns"
    body = request.model_dump(mode="json")
    assert post_json(clients["teacher"], path, body, "test").status_code == 499
    row = claim(engine.sessions)
    assert row is not None and row.queue_deadline is None
    execute(engine, row)
    with engine.sessions() as session:
        assert (
            session.get_one(AgentRun, (actor.user_id, conversation, "test")).status
            == "finished"
        )
    result = engine.queued_turn(
        actor, conversation, request, idempotency_key="test", enqueue=False
    )
    assert result and result.turn.user_message == "测试队列"
    replay = post_json(clients["teacher"], path, body, "test")
    assert replay.status_code == 200
    assert replay.json()["turn"]["id"] == result.turn.id
    assert claim(engine.sessions) is None
