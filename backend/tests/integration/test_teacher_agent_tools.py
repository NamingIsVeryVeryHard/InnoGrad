import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from typing import Protocol, TypedDict
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Client, Response
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db import AgentRun, Audit, Idempotency, QueryConversation, QueryRun, StudentProfile, Supervision, User
from app.harness.runs import RunJournal, recover
from app.teacher_agent.api import _ConfiguredPlanner
from app.teacher_agent.contract import (
    ConcurrencyConflictError, PlannerConfigError, PlannerInvalidOutputError, PlannerUnavailableError,
    ResourceNotFoundError, TurnBudget,
)
from app.teacher_agent.conversation import TeacherQueryEngine
from app.teacher_agent.grants import ActiveTurnGrant, TurnGrantStore
from app.teacher_agent.query_runs import query_scope
from test_teacher_agent_conversations import CONVERSATIONS, ROOT, question
from test_teacher_agent_mcp import rpc
import test_workflow
from test_workflow import post


env = test_workflow.env


class RevisionView(TypedDict):
    run: str
    metrics: dict[str, int]


class AgentRequest(Protocol):
    def verify_receipts(self, receipts: list[dict[str, object]]) -> None: ...


class Agent(Protocol):
    teacher: Client
    clients: dict[str, Client]
    ids: dict[str, str]
    conversation: str
    sessions: sessionmaker[Session]
    requests: list[AgentRequest]
    revisions: list[tuple[str, str, str, list[RevisionView]]]

    def ask(
        self, callback: Callable[[str], str], key: str = "ask", *,
        message: str = ..., version: int = 0, context_run_id: str | None = None,
    ) -> Response: ...

    def query(self, token: str, *, name: str = "query_papers", **body: object) -> Response: ...


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.delenv("TEACHER_AGENT_TIMEOUT_SECONDS", raising=False)
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr("app.teacher_agent.grants.time", lambda: clock.now)
    return clock


@pytest.fixture
def agent(clock, env, monkeypatch):
    app, clients, ids = env
    transport = TestClient(app)
    teacher = clients["teacher"]
    conversation = post(teacher, CONVERSATIONS, {}).json()["id"]
    monkeypatch.setattr(_ConfiguredPlanner, "mode", "pi")
    requests, revisions = [], []

    def revise(self, question, rejected, error, available):
        revisions.append((question, rejected, error, available))
        return rejected

    monkeypatch.setattr(_ConfiguredPlanner, "revise", revise)

    def ask(callback, key="ask", *, message="请比较今年和去年的论文数量", version=0, context_run_id=None):
        def analyze(self, request, issue_token):
            requests.append(request)
            return callback(issue_token())

        monkeypatch.setattr(_ConfiguredPlanner, "analyze", analyze)
        body = question(message, version)
        if context_run_id:
            body["input"]["context_run_id"] = context_run_id
        return post(teacher, f"{CONVERSATIONS}/{conversation}/turns",
                    body, key)

    def query(token, *, name="query_papers", call_id=None, request_id=None, **body):
        params = {"name": name, "arguments": body}
        if call_id is not None:
            params["_meta"] = {"pi-mcp-adapter/toolCallId": call_id}
        return transport.post(f"{ROOT}/mcp", headers={
            "Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2025-11-25",
        }, json={"jsonrpc": "2.0", "id": str(uuid4()) if request_id is None else request_id,
                 "method": "tools/call", "params": params})

    return SimpleNamespace(ask=ask, query=query, sessions=app.state.sessions, conversation=conversation,
                           requests=requests, revisions=revisions, clients=clients, teacher=teacher, ids=ids)


def tool_result(response: Response, *, is_error: bool = False):
    assert response.status_code == 200, response.text
    payload = response.json()["result"]
    assert payload["isError"] is is_error
    return payload["structuredContent"]


def fact_answer(*metrics):
    return json.dumps({"blocks": [
        {"type": "Fact", "run": f"r{index}", "metric": metric}
        for index, metric in enumerate(metrics, 1)
    ]})


def text_answer(text, kind="answer"):
    return json.dumps({"kind": kind, "blocks": [{"type": "Text", "text": text}]})


def assert_persisted(agent, *, turns, runs):
    with agent.sessions() as session:
        conversation = session.get(QueryConversation, agent.conversation)
        assert conversation.turn_count == len(conversation.turns_json) == turns
        assert session.scalar(select(func.count()).select_from(QueryRun)) == runs
        for action, expected in (("teacher_agent.turn", turns), ("teacher_agent.query", runs)):
            assert session.scalar(select(func.count()).select_from(Audit).where(Audit.action == action)) == expected
        receipt_count = session.scalar(select(func.count()).select_from(Idempotency).where(
            Idempotency.operation == f"teacher_agent.turn/{agent.conversation}"))
        assert receipt_count == turns


def test_shared_catalog_and_separate_authorizations(agent):
    login = agent.teacher.cookies["session"]
    def listing(token):
        headers = {"Authorization": f"Bearer {token}"}
        return rpc(agent.teacher, "tools/list", headers=headers).json()["result"]["tools"]

    legacy = {"filters": [{"field": "year", "value": "2026"}]}
    public = tool_result(agent.query(login, spec=legacy))
    assert public["applied_query"]["filters"][0]["value"] == "2026级"
    tokens = []
    def analyze(token):
        tokens.append(token)
        tools = {tool["name"]: tool for tool in listing(token)}
        public = {tool["name"]: tool for tool in listing(login)}
        def filter_fields(tool):
            schema = tool["inputSchema"]
            spec = schema["properties"]["spec"]["$ref"].split("/")[-1]
            return schema["$defs"][spec]["properties"]["filters"]["items"]["discriminator"]["mapping"].keys()

        agent_fields = filter_fields(tools.pop("query_papers"))
        public_fields = filter_fields(public.pop("query_papers"))
        assert agent_fields - public_fields == {"grade"}
        assert public_fields - agent_fields == {"year"}
        for name in ("list_papers", "summarize_papers"):
            internal = tools.pop(name)["inputSchema"]["properties"]
            external = public.pop(name)["inputSchema"]["properties"]
            assert internal.keys() - external.keys() == {"title_contains"}
            assert external.keys() - internal.keys() == {"keyword"}
        assert tools == public
        headers = {"Authorization": f"Bearer {token}"}
        assert agent.teacher.get("/api/v1/files/unused/download", headers=headers).status_code == 401
        view = tool_result(agent.query(token, name="summarize_papers"))
        assert view["run"] == "r1"
        tool_result(agent.query(token, name="list_competitions", year=2026))
        tool_result(agent.query(token, name="summarize_scholarships"))
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message="帮我对照论文、竞赛和奖学金申请")
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert [r["applied_query"]["domain"] for r in results] == ["paper", "competition", "scholarship"]
    for result in results:
        replay = agent.teacher.get(f"{ROOT}/runs/{result['query_run_id']}").json()
        assert replay["applied_query"] == result["applied_query"]
    assert agent.query(tokens[0], name="list_competitions").status_code == 404
    assert_persisted(agent, turns=1, runs=4)


def test_paper_calendar_range_and_grade_are_independent(agent):
    dates = {"from": "2026-01-01", "to": "2026-12-31", "field": "publication_date"}

    def analyze(token):
        failure = agent.query(token, spec={"filters": [{"field": "year", "value": "2026"}]})
        error = tool_result(failure, is_error=True)
        assert error["code"] == "RETRYABLE_TOOL_INPUT"
        assert "time_range" in error["message"] and "grade" in error["message"]
        spec = {"time_range": dates, "filters": [{"field": "grade", "operator": "in", "value": ["2023级", "2024级"]}],
                "group_by": ["grade"], "sort": {"field": "grade"}}
        receipt = tool_result(agent.query(token, spec=spec))
        assert receipt["run"] == "r1"
        scope = receipt["applied_query"]
        assert scope["time_range"] == dates
        assert scope["filters"] == spec["filters"]
        assert scope["group_by"] == ["grade"]
        assert scope["sort"]["field"] == "grade"
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    query = response.json()["result"]["applied_query"]
    assert query["time_range"] == dates
    assert query["filters"] == [{"field": "year", "operator": "in", "value": ["2023级", "2024级"]}]
    assert query["group_by"] == ["year"]
    assert query["sort"]["field"] == "year"
    assert_persisted(agent, turns=1, runs=1)


def test_tool_input_correction_does_not_inherit_last_query(agent):
    def analyze(token):
        first = agent.query(token, spec={"group_by": ["degree"]})
        view = tool_result(first)
        assert view["run"] == "r1"
        failure = agent.query(token, spec={"filters": [{"field": "degree", "value": "PhD-private"}]})
        error = tool_result(failure, is_error=True)
        assert error["code"] == "RETRYABLE_TOOL_INPUT"
        assert all(candidate in error["message"] for candidate in ("degree", "博士", "硕士"))
        assert "PhD-private" not in failure.text
        corrected = agent.query(token, spec={"filters": [{"field": "degree", "value": "博士"}]})
        assert tool_result(corrected)["run"] == "r2"
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [result["query_run_id"] for result in body["results"]] == body["turn"]["run_ids"]
    assert body["result"]["applied_query"]["group_by"] == []
    assert body["result"]["applied_query"]["filters"] == [{"field": "degree", "operator": "eq", "value": "博士"}]
    assert_persisted(agent, turns=1, runs=2)


def test_correction_identifies_known_fields_without_echoing_unknown_input(agent):
    def analyze(token):
        args = {"year": 2026, "degree": "博士"}
        failure = agent.query(token, name="summarize_papers", **args, private_key="private_value")
        notice = tool_result(failure, is_error=True)["message"]
        assert "year" in notice and "degree" in notice
        assert "private" not in failure.text
        assert tool_result(agent.query(token, name="summarize_papers", **args))["run"] == "r1"
        return fact_answer("paper_record_count")

    assert agent.ask(analyze).status_code == 200
    assert_persisted(agent, turns=1, runs=1)


def test_outside_and_nonexistent_names_are_indistinguishable_and_correctable(agent):
    outside_name, missing_name = "组外合成学生", "未登记合成学生"
    with agent.sessions.begin() as session:
        session.add(User(username="out_of_scope", name=outside_name, role="student", password_hash="unused"))
        visible_name = session.get(User, agent.ids["student1"]).name

    def analyze(token):
        def portrait(name):
            return agent.query(token, spec={"operation": "portrait", "filters": [
                {"field": "student_name", "operator": "eq", "value": name},
            ]})

        outside, missing = portrait(outside_name), portrait(missing_name)
        error = tool_result(outside, is_error=True)
        assert error == tool_result(missing, is_error=True)
        assert error["code"] == "RETRYABLE_TOOL_INPUT"
        for response in (outside, missing):
            assert outside_name not in response.text and missing_name not in response.text
        view = tool_result(portrait(visible_name))
        assert view["portrait"]["student_id"] == agent.ids["student1"]
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert response.json()["turn"]["answer"]["blocks"][0]["run"] == "r1"
    assert_persisted(agent, turns=1, runs=1)


def test_third_tool_input_failure_discards_previews_and_stops_turn(agent):
    def analyze(token):
        tool_result(agent.query(token, spec={}))
        for body in ({"spec": {}, "patch": {}}, {"patch": {"operation": "portrait"}}):
            response = agent.query(token, **body)
            assert tool_result(response, is_error=True)["code"] == "RETRYABLE_TOOL_INPUT"
        exhausted = agent.query(token)
        assert exhausted.status_code == 502, exhausted.text
        assert agent.query(token, spec={}).status_code == 502
        return text_answer("查询已结束")

    assert agent.query("turn_invalid").status_code == 404
    response = agent.ask(analyze)
    assert response.status_code == 502
    assert response.json()["code"] == "INVALID_PLANNER_OUTPUT"
    assert_persisted(agent, turns=0, runs=0)


def test_call_ids_are_unique_within_a_grant_for_standard_and_pi_clients(agent):
    def analyze(token):
        standard = tool_result(agent.query(token, request_id=7, spec={}))
        assert agent.query(token, request_id=7, spec={}).status_code == 502
        pi = tool_result(agent.query(token, call_id="pi-call", spec={}))
        assert agent.query(token, call_id="pi-call", spec={}).status_code == 502
        assert standard["query_run_id"] != pi["query_run_id"]
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert_persisted(agent, turns=1, runs=2)


@pytest.mark.parametrize("exhausted", [False, True])
def test_transient_turn_retry_revokes_old_grant_and_only_persists_final_attempt(agent, exhausted):
    tokens, run_ids = [], []

    def analyze(token):
        if tokens:
            assert agent.query(tokens[0], spec={}).status_code == 404
        tokens.append(token)
        preview = agent.query(token, spec={})
        run_ids.append(tool_result(preview)["query_run_id"])
        if len(tokens) == 1 or exhausted:
            raise PlannerUnavailableError("连接中断", retry_after_seconds=2)
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert len(set(tokens)) == len(set(run_ids)) == 2
    if exhausted:
        assert response.status_code == 503
        assert response.json()["code"] == "PLANNER_UNAVAILABLE"
        assert response.headers["Retry-After"] == "2"
        assert_persisted(agent, turns=0, runs=0)
    else:
        assert response.status_code == 200, response.text
        assert response.json()["turn"]["run_ids"] == [run_ids[-1]]
        assert agent.ask(lambda _: pytest.fail("duplicate model call")).json()["turn"]["run_ids"] == [run_ids[-1]]
        assert_persisted(agent, turns=1, runs=1)


@pytest.mark.parametrize("change", ["scope", "version", "invalid_token", "config"])
def test_fatal_turn_failures_skip_retry(agent, change):
    tokens = []

    def analyze(token):
        tokens.append(token)
        if change == "invalid_token":
            assert agent.query(token + "bad", spec={}).status_code == 404
            raise PlannerInvalidOutputError("查询授权失败")
        if change == "config":
            raise PlannerConfigError("规划实例配置无效")
        with agent.sessions.begin() as session:
            if change == "scope":
                relation = session.scalar(select(Supervision).where(Supervision.teacher_id == agent.ids["teacher"]))
                relation.valid_to = "2000-01-01"
            else:
                session.get(QueryConversation, agent.conversation).lock_version += 1
        raise PlannerUnavailableError("连接中断")

    response = agent.ask(analyze)
    assert response.status_code == {"scope": 409, "version": 409, "invalid_token": 502, "config": 503}[change]
    assert len(tokens) == 1
    assert_persisted(agent, turns=0, runs=0)


def test_tool_result_is_final_and_history_never_requeries(agent, monkeypatch):
    from app.teacher_agent import conversation, query_runs

    run_ids = []
    original = conversation.materialize
    calls = []

    def count(*args, **kwargs):
        calls.append(kwargs["run_id"])
        return original(*args, **kwargs)

    monkeypatch.setattr(conversation, "materialize", count)
    monkeypatch.setattr(query_runs, "materialize", count)

    def analyze(token):
        response = agent.query(token, spec={
            "operation": "portrait", "filters": [{"field": "student_id", "value": agent.ids["student1"]}],
        })
        run_ids.append(tool_result(response)["query_run_id"])
        if len(run_ids) == 1:
            with agent.sessions.begin() as session:
                profile = session.scalar(select(StudentProfile).where(StudentProfile.user_id == agent.ids["student1"]))
                profile.major = "新专业"
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert run_ids == [result["query_run_id"]]
    assert result["portrait"]["major"] != "新专业"
    assert agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}").json()["latest_result"] == result
    assert agent.teacher.get(f"{ROOT}/runs/{run_ids[0]}").json() == result
    assert agent.ask(lambda _: pytest.fail("idempotent replay called agent")).json()["result"] == result
    assert calls == run_ids
    assert_persisted(agent, turns=1, runs=1)
    fresh = agent.ask(analyze, key="fresh", version=1)
    assert fresh.json()["result"]["portrait"]["major"] == "新专业"
    assert len(calls) == 2


@pytest.mark.parametrize("invalid", [{"summary": None}, {"status": "chat_reply", "summary": None}])
def test_unreadable_saved_result_never_falls_back_to_a_fresh_query(agent, invalid):
    def analyze(token):
        tool_result(agent.query(token, spec={}))
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    run_id = response.json()["result"]["query_run_id"]
    with agent.sessions.begin() as session:
        run = session.get(QueryRun, run_id)
        run.result = {**run.result, **invalid}
    assert agent.teacher.get(f"{ROOT}/runs/{run_id}").status_code == 404
    detail = agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}")
    assert detail.status_code == 200
    assert detail.json()["latest_result"] is None
    assert_persisted(agent, turns=1, runs=1)


def test_stop_during_final_transaction_cannot_cancel_a_committing_turn(agent, monkeypatch):
    from app.teacher_agent import conversation
    from app.teacher_agent.turn_control import current_turn

    started = Event()
    original = conversation.save_result

    def stop(control):
        started.set()
        return control.update("stop")

    def race(*args, **kwargs):
        nonlocal stopping
        stopping = pool.submit(stop, current_turn.get())
        assert started.wait(2)
        return original(*args, **kwargs)

    def analyze(token):
        tool_result(agent.query(token, spec={}))
        return fact_answer("paper_record_count")

    stopping = None
    monkeypatch.setattr(conversation, "save_result", race)
    with ThreadPoolExecutor(max_workers=1) as pool:
        response = agent.ask(analyze)
        assert response.status_code == 200, response.text
        with pytest.raises(ConcurrencyConflictError):
            stopping.result(timeout=2)
    assert_persisted(agent, turns=1, runs=1)


def test_ambiguous_commit_uses_receipt_before_retrying(agent, monkeypatch):
    write_once = TeacherQueryEngine._write_once
    run_ids = []

    def lose_commit_acknowledgment(self, *args):
        write_once(self, *args)
        raise SQLAlchemyError("commit acknowledgment lost")

    def analyze(token):
        preview = agent.query(token, spec={})
        run_ids.append(tool_result(preview)["query_run_id"])
        return fact_answer("paper_record_count")

    monkeypatch.setattr(TeacherQueryEngine, "_write_once", lose_commit_acknowledgment)
    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert len(run_ids) == 1
    assert response.json()["turn"]["run_ids"] == run_ids
    assert response.json()["turn"]["answer"]["blocks"][0]["metric"] == "paper_record_count"
    assert_persisted(agent, turns=1, runs=1)


@pytest.mark.parametrize("reply", [text_answer("请选择学生。", "clarification"), "请选择学生。"])
def test_duplicate_name_has_zero_cards_and_only_visible_candidates(agent, reply: str) -> None:
    with agent.sessions.begin() as session:
        for username in ("student1", "student2"):
            session.get(User, agent.ids[username]).name = "同名学生"
        session.add(User(username="out_of_scope", name="同名学生", role="student", password_hash="unused"))

    def analyze(token):
        response = agent.query(token, spec={
            "operation": "portrait", "filters": [{"field": "student_name", "value": "同名学生", "operator": "eq"}],
        })
        view = tool_result(response)
        assert view["code"] == "CLARIFICATION_NEEDED" and "query_run_id" not in view
        assert {candidate["student_id"] for candidate in view["clarification"]["student_candidates"]} == {
            agent.ids["student1"], agent.ids["student2"],
        }
        return reply

    response = agent.ask(analyze, message="查看同名学生的画像")
    assert response.status_code == 200, response.text
    assert len(agent.requests) == 1
    body = response.json()
    assert body["turn"]["answer"]["kind"] == "clarification"
    assert body["result"]["status"] == "clarification_needed"
    assert body["results"] == body["turn"]["run_ids"] == []
    assert body["result"]["query_run_id"] is None
    assert {candidate["student_id"] for candidate in body["result"]["clarification"]["student_candidates"]} == {
        agent.ids["student1"], agent.ids["student2"],
    }
    assert_persisted(agent, turns=1, runs=0)

    def choose(token):
        result = agent.query(token, spec={
            "operation": "portrait", "filters": [{"field": "student_id", "value": agent.ids["student2"]}],
        })
        assert tool_result(result)["run"] == "r1"
        return fact_answer("paper_record_count")

    selected = agent.ask(choose, key="choice", version=1, message=f"查看 {agent.ids['student2']} 的画像")
    assert selected.status_code == 200, selected.text
    assert selected.json()["result"]["portrait"]["student_id"] == agent.ids["student2"]
    assert_persisted(agent, turns=2, runs=1)


@pytest.mark.parametrize("argument", ["spec", "get_student_portrait"])
def test_explicit_scoped_candidate_id_can_be_queried_in_same_turn(agent, argument):
    duplicate_name = "论文" if argument == "spec" else "同名学生"
    with agent.sessions.begin() as session:
        for username in ("student1", "student2"):
            session.get(User, agent.ids[username]).name = duplicate_name
        unrelated = User(username="unrelated_student", name="其他学生", role="student", password_hash="unused")
        outside = User(username="outside_student", name=duplicate_name, role="student", password_hash="unused")
        session.add_all([unrelated, outside])
        session.flush()
        session.add(Supervision(teacher_id=agent.ids["teacher"], student_id=unrelated.id, valid_from="2000-01-01"))
        unrelated_id, outside_id = unrelated.id, outside.id

    chosen_id = agent.ids["student2"]

    def analyze(token):
        clarification = tool_result(agent.query(token, spec={"operation": "portrait", "filters": [
            {"field": "student_name", "operator": "eq", "value": duplicate_name},
        ]}))
        assert clarification["code"] == "CLARIFICATION_NEEDED"
        def portrait(student_id):
            if argument == "get_student_portrait":
                return agent.query(token, name=argument, student_id=student_id)
            return agent.query(token, spec={"operation": "portrait", "filters": [
                {"field": "student_id", "value": student_id},
            ]})

        assert portrait(outside_id).status_code == 404
        assert tool_result(portrait(unrelated_id)) == clarification
        view = tool_result(portrait(chosen_id))
        assert view["portrait"]["student_id"] == chosen_id
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message=f"查看{duplicate_name}的画像")
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["results"]) == 1 and body["result"] == body["results"][0]
    assert body["result"]["portrait"]["student_id"] == chosen_id
    assert {candidate["student_id"] for candidate in body["turn"]["clarification"]["student_candidates"]} == {
        agent.ids["student1"], agent.ids["student2"],
    }
    history = agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}").json()
    assert history["turns"][0]["clarification"] == body["turn"]["clarification"]
    assert_persisted(agent, turns=1, runs=1)
    with agent.sessions() as session:
        turn = session.get(QueryConversation, agent.conversation).turns_json[0]
        assert duplicate_name not in turn["user_message"]
        assert set(turn) == {
            "id", "turn_index", "input_mode", "user_message", "resolved_query_spec",
            "planner_trace", "status", "run_ids", "created_at", "answer", "candidate_tokens", "selection_query",
        }
        assert len(set(turn["candidate_tokens"])) == 2
        assert not set(turn["candidate_tokens"]).intersection(agent.ids.values())
        assert turn["selection_query"]["filters"][0]["value"] == "selected-student"
        assert session.scalar(select(QueryRun)).applied_query["filters"] == [
            {"field": "student_id", "operator": "eq", "value": chosen_id},
        ]


def test_clarification_preserves_preceding_successful_query(agent):
    with agent.sessions.begin() as session:
        for username in ("student1", "student2"):
            session.get(User, agent.ids[username]).name = "同名学生"

    run_ids = []

    def analyze(token):
        first = agent.query(token, spec={"operation": "portrait", "filters": [
            {"field": "student_id", "value": agent.ids["student1"]},
        ]})
        run_ids.append(tool_result(first)["query_run_id"])
        second = agent.query(token, spec={
            "operation": "portrait", "filters": [{"field": "student_name", "value": "同名学生"}],
        })
        clarification = tool_result(second)
        assert clarification["code"] == "CLARIFICATION_NEEDED"
        assert tool_result(agent.query(token, spec={"page_size": 10})) == clarification
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["turn"]["run_id"] == run_ids[0] and body["turn"]["run_ids"] == run_ids
    assert len(body["results"]) == 1 and body["result"] == body["results"][0]
    assert body["turn"]["answer"]["blocks"][0]["run"] == "r1"
    assert {candidate["student_id"] for candidate in body["turn"]["clarification"]["student_candidates"]} == {
        agent.ids["student1"], agent.ids["student2"],
    }
    assert_persisted(agent, turns=1, runs=1)
    replay = agent.ask(lambda _: pytest.fail("replay called planner")).json()
    history = agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}").json()
    for turn in (replay["turn"], history["turns"][0]):
        assert turn["clarification"] == body["turn"]["clarification"]
        assert turn["clarification"]["selection_query"]["operation"] == "portrait"
        assert turn["run_ids"] == run_ids


@pytest.mark.parametrize(("kind", "text", "status"), [
    ("clarification", "您想查看今年还是去年的论文？", "clarification_needed"),
    ("unsupported", "目前无法查询这个范围。", "unsupported_domain"),
    ("answer", "可以先看 2026 年，再比较两个学期。", "chat_reply"),
    ("answer", "可以分 3 条说明。", "chat_reply"),
])
def test_zero_call_answer_keeps_literal_text_only_in_immediate_response(agent, kind, text, status):
    response = agent.ask(lambda _: text_answer(text, kind))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["results"] == body["turn"]["run_ids"] == []
    assert body["result"]["query_run_id"] is None
    assert body["result"]["status"] == status
    answer = body["turn"]["answer"]
    assert answer["kind"] == kind
    assert answer["blocks"][0]["text"] == text
    assert body["turn"]["answer_error"] is None
    replay = agent.ask(lambda _: pytest.fail("replay called the model")).json()
    assert replay["turn"]["id"] == body["turn"]["id"]
    assert replay["turn"]["run_id"] is None and replay["turn"]["run_ids"] == replay["results"] == []
    assert replay["turn"]["answer"] is None
    assert text not in json.dumps(replay, ensure_ascii=False)
    assert_persisted(agent, turns=1, runs=0)


@pytest.mark.parametrize("invalid", [
    pytest.param('{"analysis":"旧格式"}', id="legacy"),
    pytest.param(text_answer("文" * 4001, "clarification"), id="oversized"),
    pytest.param(text_answer("问题\x00", "clarification"), id="control-character"),
])
def test_invalid_output_without_results_exhausts_retry_and_rolls_back(agent, invalid):
    response = agent.ask(lambda _: invalid)
    assert response.status_code == 502
    assert response.json()["code"] == "INVALID_PLANNER_OUTPUT"
    assert len(agent.requests) == 2
    assert agent.requests[0].feedback is None and agent.requests[1].feedback
    assert "无可用 run" in agent.requests[1].feedback and "blocks" in agent.requests[1].feedback
    assert_persisted(agent, turns=0, runs=0)


@pytest.mark.parametrize("follow_up", [False, True])
def test_unanswered_query_retries_with_a_fresh_grant_and_no_extra_history(agent, follow_up):
    def overview(token):
        view = tool_result(agent.query(token, name="summarize_papers", year=2026))
        assert view["run"] == "r1"
        return fact_answer("paper_record_count")

    if follow_up:
        assert agent.ask(overview).status_code == 200
    tokens = []

    def followup(token):
        tokens.append(token)
        if len(tokens) == 1:
            return '{"analysis":"已查看。","views":[]}'
        assert agent.query(tokens[0], spec={}).status_code == 404
        view = tool_result(agent.query(token, name="list_papers", year=2026, publication_status="published"))
        assert view["run"] == "r1"
        return fact_answer("paper_record_count")

    message = "已发表的是哪几篇？" if follow_up else "请列出今年已发表的论文。"
    reply = agent.ask(followup, key="followup", message=message, version=int(follow_up))
    assert reply.status_code == 200, reply.text
    assert reply.json()["result"]["status"] == "ok"
    assert reply.json()["result"]["applied_query"]["time_range"]["field"] == "publication_date"
    assert len(set(tokens)) == 2
    expected = 2 if follow_up else 1
    assert_persisted(agent, turns=expected, runs=expected)


@pytest.mark.parametrize("choose_earlier", [False, True])
def test_selected_student_uses_only_current_or_explicit_query_context(agent, choose_earlier):
    students = [agent.ids["student1"], agent.ids["student2"]]

    def compare(token):
        missing = tool_result(agent.query(token, name="list_papers", student_id="selected-student"),
                              is_error=True)
        assert missing["code"] == "RETRYABLE_TOOL_INPUT"
        for student in students:
            tool_result(agent.query(token, name="list_papers", student_id=student))
        return fact_answer("paper_record_count", "paper_record_count")

    initial = agent.ask(compare, message="比较演示学生一和演示学生二的论文")
    assert initial.status_code == 200, initial.text
    first, second = initial.json()["turn"]["run_ids"]
    other = post(agent.teacher, CONVERSATIONS, {}).json()["id"]
    body = question("看看他的申请", 0)
    body["input"]["context_run_id"] = first
    assert post(agent.teacher, f"{CONVERSATIONS}/{other}/turns", body).status_code == 404
    assert len(agent.requests) == 1

    def followup(token):
        view = tool_result(agent.query(token, name="summarize_scholarships", student_id="selected-student"))
        assert view["run"] == "r1"
        return fact_answer("application_count")

    response = agent.ask(followup, key="next", message="看看他的申请", version=1,
                         context_run_id=first if choose_earlier else None)
    assert response.status_code == 200, response.text
    expected = students[0 if choose_earlier else 1]
    assert response.json()["result"]["applied_query"]["filters"][0]["value"] == expected
    request = agent.requests[-1]
    assert request.previous_spec.filters[0].value == "selected-student"
    entry, = request.history
    assert len(entry["queries"]) == 2
    assert all(q["filters"][0]["value"] == "selected-student" for q in entry["queries"])
    serialized = json.dumps(entry, ensure_ascii=False)
    assert all(value not in serialized for value in [*students, first, second, "演示学生一", "演示学生二"])


def test_agent_paper_list_includes_bindable_counts_even_for_an_items_only_projection(agent: Agent) -> None:
    spec = {"operation": "list", "include": ["items"]}
    public = tool_result(agent.query(agent.teacher.cookies["session"], spec=spec))
    assert public["summary"]["metrics"] == []

    def analyze(token: str) -> str:
        view = tool_result(agent.query(token, spec=spec))
        assert {"paper_record_count", "paper_student_count"} <= view["metrics"].keys()
        return fact_answer("paper_student_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert response.json()["turn"]["answer_error"] is None
    assert agent.revisions == []


def test_multiple_tool_queries_have_one_turn_and_no_reusable_grant(agent: Agent) -> None:
    tokens: list[str] = []
    run_ids: list[str] = []

    def analyze(token: str) -> str:
        tokens.append(token)
        for year in (2026, 2025):
            response = agent.query(token, spec={"time_range": {"from": f"{year}-01-01", "to": f"{year}-12-31"}})
            view = tool_result(response)
            assert set(view) >= {"query_run_id", "metrics", "run", "items"}
            assert "metric_refs" not in view
            assert view["run"] == f"r{len(run_ids) + 1}"
            assert view["metrics"]["paper_record_count"] == 0
            run_ids.append(view["query_run_id"])
        output = json.loads(fact_answer("paper_record_count", "paper_record_count"))
        output["blocks"].append({"type": "Inference", "runs": ["r1", "r2"], "text": "建议比较两个学期。"})
        return json.dumps(output)

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["turn"]["run_ids"] == run_ids
    assert [result["query_run_id"] for result in body["results"]] == run_ids
    assert body["result"] == body["results"][-1]
    assert {"analysis", "analysis_notice", "visual"}.isdisjoint(body)
    facts = body["turn"]["answer"]["blocks"]
    assert facts[-1] == {"type": "Inference", "runs": ["r1", "r2"], "text": "建议比较两个学期。"}
    assert [(block["run"], block["metric"]) for block in facts[:-1]] == [
        ("r1", "paper_record_count"), ("r2", "paper_record_count"),
    ]
    assert agent.query(tokens[0], spec={}).status_code == 404
    invalid_after_revoke = agent.query(tokens[0], spec={}, patch={})
    assert invalid_after_revoke.status_code == 404
    assert "result" not in invalid_after_revoke.json()
    with agent.sessions.begin() as session:
        session.get_one(QueryRun, run_ids[0]).created_at = "2099-01-01"
        session.get_one(QueryRun, run_ids[1]).created_at = "2000-01-01"
    replay = agent.ask(lambda _: pytest.fail("duplicate model call")).json()
    assert replay["turn"]["run_ids"] == run_ids
    assert [result["query_run_id"] for result in replay["results"]] == run_ids
    history = agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}").json()
    assert len(history["turns"]) == 1
    assert "建议比较两个学期。" not in json.dumps([history, replay], ensure_ascii=False)
    assert [item["query_run_id"] for item in history["latest_results"]] == run_ids
    assert agent.clients["manager"].get(f"{ROOT}/runs/{run_ids[0]}").status_code == 404
    drill = post(agent.teacher, f"{CONVERSATIONS}/{agent.conversation}/turns", {
        "expected_lock_version": 1,
        "input": {"mode": "drilldown_patch", "parent_run_id": run_ids[0], "patch": {"operation": "list"}},
    })
    assert drill.status_code == 200, drill.text
    assert drill.json()["result"]["applied_query"]["time_range"]["from"] == "2026-01-01"


def test_failed_agent_turn_rolls_back_calls_and_caps_queries(agent):
    def analyze(token):
        assert tool_result(agent.query(token, spec={}, teacher_id=agent.ids["manager"]), is_error=True)[
            "code"] == "RETRYABLE_TOOL_INPUT"
        for _ in range(TurnBudget().max_queries):
            tool_result(agent.query(token, spec={}))
        assert agent.query(token, spec={}).status_code == 404
        raise PlannerUnavailableError("连接中断")

    assert agent.ask(analyze).status_code == 503
    assert_persisted(agent, turns=0, runs=0)


@pytest.mark.parametrize("invalid", [
    '<a2ui>\nroot = Metric("r1", "paper_record_count", 99999)\n</a2ui>',
    '{"blocks":[{"type":"Fact","run":"r1","metric":"paper_record_count","value":99999}]}',
])
def test_invalid_answer_keeps_only_final_verified_results(agent: Agent, invalid: str) -> None:
    runs = []

    def analyze(token: str) -> str:
        runs.append(tool_result(agent.query(token, spec={}))["query_run_id"])
        return invalid

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(runs) == len(agent.revisions) == 1
    _, rejected, error, available = agent.revisions[0]
    assert rejected == invalid and error
    assert available[0]["run"] == "r1"
    assert available[0]["metrics"]["paper_record_count"] == 0
    assert body["turn"]["run_ids"] == runs
    assert body["turn"]["answer"] is None and body["turn"]["answer_error"]
    assert "99999" not in response.text
    replay = agent.ask(lambda _: pytest.fail("replay called planner")).json()
    assert replay["turn"]["answer_error"] == body["turn"]["answer_error"]
    assert_persisted(agent, turns=1, runs=1)
    assert len(body["results"]) == 1
    assert body["results"][0]["query_run_id"] == body["turn"]["run_ids"][0]


def test_query_retry_still_allows_one_tool_free_answer_repair(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> None:
    calls, revisions = [], []

    def analyze(token: str) -> str:
        if len(agent.requests) == 1:
            raise PlannerUnavailableError("连接提前断开")
        calls.append(tool_result(agent.query(token, name="summarize_papers", year=2026))["query_run_id"])
        return '{"blocks":[{"type":"Text","text":"已收到"}]}],"surfaces":[]}'

    def revise(self: _ConfiguredPlanner, question: str, rejected: str, error: str, available: list[RevisionView]) -> str:
        revisions.append(available)
        return fact_answer("paper_record_count")

    monkeypatch.setattr(_ConfiguredPlanner, "revise", revise)
    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert len(agent.requests) == 2 and len(calls) == len(revisions) == 1
    assert response.json()["turn"]["run_ids"] == calls
    assert response.json()["turn"]["answer_error"] is None
    assert_persisted(agent, turns=1, runs=1)


@pytest.mark.parametrize(("invalid", "notice"), [
    ('{"blocks": []}]}', "回答格式有误"),
    (fact_answer("paper_record_count").replace("r1", "r9"), "回答引用"),
])
def test_answer_error_identifies_what_failed_without_invalidating_query(agent, invalid, notice):
    def analyze(token: str) -> str:
        tool_result(agent.query(token, spec={}))
        return invalid

    body = agent.ask(analyze).json()
    assert notice in body["turn"]["answer_error"]
    assert body["result"]["status"] == "ok"


@pytest.mark.parametrize("revoke", [False, True])
def test_answer_revision_reuses_verified_query_and_rechecks_scope(agent: Agent, monkeypatch: pytest.MonkeyPatch, revoke: bool) -> None:
    runs = []

    def analyze(token: str) -> str:
        runs.append(tool_result(agent.query(token, spec={}))["query_run_id"])
        return "{}"

    def revise(self: _ConfiguredPlanner, question: str, rejected: str, error: str, available: list[RevisionView]) -> str:
        assert rejected == "{}" and error and available[0]["run"] == "r1"
        if revoke:
            with agent.sessions.begin() as session:
                link = session.scalar(select(Supervision).where(Supervision.teacher_id == agent.ids["teacher"]))
                assert link is not None
                link.valid_to = "2000-01-01"
        return fact_answer("paper_record_count")

    monkeypatch.setattr(_ConfiguredPlanner, "revise", revise)
    response = agent.ask(analyze)
    assert len(runs) == 1
    if revoke:
        assert response.status_code == 409
        assert_persisted(agent, turns=0, runs=0)
    else:
        assert response.status_code == 200
        assert response.json()["turn"]["run_ids"] == runs
        assert response.json()["turn"]["answer"]["blocks"][0]["metric"] == "paper_record_count"
        assert_persisted(agent, turns=1, runs=1)


@pytest.mark.parametrize("change", ["identifier", "value", "dropped", "none"])
def test_runtime_receipts_match_authorized_calls(agent: Agent, change: str) -> None:
    def analyze(token: str) -> str:
        view = tool_result(agent.query(token, name="summarize_papers", year=2026))
        if change == "identifier":
            view["query_run_id"] = str(uuid4())
        if change == "value":
            view["metrics"]["paper_record_count"] = 12345
        agent.requests[-1].verify_receipts([] if change == "dropped" else [view])
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == (200 if change == "none" else 502)
    expected = int(change == "none")
    assert_persisted(agent, turns=expected, runs=expected)


def test_tool_portrait_respects_live_teacher_scope(agent: Agent) -> None:
    def analyze(token: str) -> str:
        def portrait(student_id: str) -> Response:
            return agent.query(token, spec={"operation": "portrait",
                               "filters": [{"field": "student_id", "value": student_id}]})

        assert portrait(agent.ids["manager"]).status_code == 404
        response = portrait(agent.ids["student1"])
        view = tool_result(response)
        assert view["portrait"]["student_id"] == agent.ids["student1"]
        return json.dumps({"surfaces": [{"component": "Portrait", "run": view["run"]}]})

    assert agent.ask(analyze).status_code == 200


def test_revocation_and_expiry_invalidate_live_callbacks(agent: Agent, clock: SimpleNamespace) -> None:
    def analyze(token: str) -> str:
        tool_result(agent.query(token, spec={}))
        with agent.sessions.begin() as session:
            relation = session.scalar(select(Supervision).where(Supervision.teacher_id == agent.ids["teacher"]))
            assert relation is not None
            relation.valid_to = "2000-01-01"
        assert agent.query(token, spec={"filters": [
            {"field": "student_name", "value": "未登记合成学生"},
        ]}).status_code == 409
        return text_answer("查询已结束")

    assert agent.ask(analyze).status_code == 409

    def expire(token: str) -> str:
        assert tool_result(agent.query(token, spec={}))["run"] == "r1"
        clock.now += 60
        assert tool_result(agent.query(token, spec={}))["run"] == "r2"
        clock.now += 60
        assert agent.query(token, spec={}).status_code == 404
        return fact_answer("paper_record_count", "paper_record_count")

    assert agent.ask(expire, key="expired").status_code == 200
    assert_persisted(agent, turns=1, runs=2)


def test_workers_share_call_ids_budget_and_receipts(agent: Agent, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUERIES", "2")
    workers = [TeacherQueryEngine(agent.sessions, planner=_ConfiguredPlanner()) for _ in range(2)]

    def analyze(token: str) -> str:
        barrier = Barrier(2)

        def query(index: int, call_id: str) -> dict[str, object]:
            barrier.wait(timeout=5)
            return workers[index].query_for_agent(token, {"spec": {}}, call_id, "query_papers")

        receipts: list[dict[str, object]] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            for ids, rejected in ((("same", "same"), PlannerInvalidOutputError),
                                  (("second", "third"), ResourceNotFoundError)):
                futures = [pool.submit(query, index, ident) for index, ident in enumerate(ids)]
                for future in futures:
                    if future.exception(timeout=10):
                        with pytest.raises(rejected):
                            future.result()
                    else:
                        receipts.append(future.result())
        assert [(r["run"], r["remaining_queries"]) for r in receipts] == [("r1", 1), ("r2", 0)]
        agent.requests[-1].verify_receipts(receipts)
        return fact_answer("paper_record_count", "paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert_persisted(agent, turns=1, runs=2)


@pytest.mark.parametrize("finalized", [False, True])
def test_recovered_turn_replaces_orphan_grant_immediately(agent: Agent, finalized: bool) -> None:
    key = agent.ids["teacher"], agent.conversation, "restart"
    with agent.sessions() as session:
        teacher = session.get_one(User, key[0])
        digest = query_scope(session, teacher)[1]
        grant = ActiveTurnGrant(
            teacher_id=teacher.id, conversation_id=agent.conversation, turn_id=str(uuid4()),
            version=0, scope_digest=digest, selected=[], budget=TurnBudget(), role=teacher.role,
        )
    journal = RunJournal(agent.sessions, key, digest, "pi")
    journal.publish("running")
    old = TurnGrantStore(agent.sessions)
    old.issue("abandoned", grant, key[2], journal.owner)
    if finalized:
        old.finalize("abandoned")
    with pytest.raises(ConcurrencyConflictError):
        old.issue("duplicate", grant, key[2], journal.owner)
    with agent.sessions.begin() as session:
        session.get_one(AgentRun, key).lease_until = "2000-01-01T00:00:00+00:00"
    recover(agent.sessions)

    def retry(token: str) -> str:
        with pytest.raises(ResourceNotFoundError):
            old.finalize("abandoned")
        old.revoke("abandoned")
        assert tool_result(agent.query(token, spec={}))["run"] == "r1"
        return fact_answer("paper_record_count")

    response = agent.ask(retry, key=key[2])
    assert response.status_code == 200, response.text
    assert_persisted(agent, turns=1, runs=1)


def test_callbacks_require_current_running_lease(agent: Agent) -> None:
    def analyze(token: str) -> str:
        for field, value in (("owner", "replacement"), ("status", "stopping"),
                             ("lease_until", "2000-01-01"), ("scope_digest", "revoked")):
            with agent.sessions.begin() as session:
                row = session.get(AgentRun, (agent.ids["teacher"], agent.conversation, "ask"))
                assert row is not None
                original = getattr(row, field)
                setattr(row, field, value)
            assert agent.query(token, spec={}).status_code == 404
            with agent.sessions.begin() as session:
                row = session.get(AgentRun, (agent.ids["teacher"], agent.conversation, "ask"))
                assert row is not None
                setattr(row, field, original)
        assert tool_result(agent.query(token, spec={}))["run"] == "r1"
        return fact_answer("paper_record_count")

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    assert_persisted(agent, turns=1, runs=1)


def test_invalid_express_binding_rejects_partial_answer_and_preserves_verified_query(agent: Agent) -> None:
    draft = (
        '暂无申报。<a2ui>\nroot = Metric("r1", "paper_record_count")\n</a2ui>'
        '<a2ui>\nroot = Metric("r9", "unavailable")\n</a2ui>后续说明。'
    )

    def analyze(token: str) -> str:
        tool_result(agent.query(token, spec={}))
        return draft

    response = agent.ask(analyze)
    assert response.status_code == 200, response.text
    body = response.json()
    turn = body["turn"]
    assert turn["answer"] is None and "回答引用" in turn["answer_error"]
    assert turn["run_ids"] == [body["result"]["query_run_id"]]
    assert body["result"]["status"] == "ok"
    (_, rejected, feedback, available), = agent.revisions
    assert rejected == draft
    assert all(value in feedback for value in ("Metric", "r9", "可用：r1"))
    assert available[0]["metrics"]["paper_record_count"] == 0
    for text in ("暂无申报。", "后续说明。", "unavailable"):
        assert text not in str(turn)
    history = agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}").json()["turns"][0]
    assert history["answer_error"] == turn["answer_error"]
    assert not history.get("messages")
    assert history["run_ids"] == turn["run_ids"]
    assert_persisted(agent, turns=1, runs=1)
