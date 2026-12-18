import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol, TypedDict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Client, Response
from sqlalchemy import func, select

from app.db import Idempotency, QueryConversation, QueryRun, Supervision, User
from app.teacher_agent import ActorContext, PaperQuerySpec
from app.teacher_agent.contract import QuerySpec, ResourceNotFoundError
import test_workflow
from test_workflow import post, submitted

env = test_workflow.env
AppEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]


def post_json(client: Client, path: str, body: object, key: str | None = None) -> Response:
    return post(client, path, body, key)


class HistoryQuery(TypedDict):
    filters: list[dict[str, object]]


class HistoryEntry(TypedDict):
    question: str
    queries: list[HistoryQuery]


class PlannerInput(Protocol):
    user_message: str
    history: tuple[HistoryEntry, ...]
    previous_spec: QuerySpec | None


ROOT = "/api/v1/teacher-agent"
CONVERSATIONS = ROOT + "/conversations"


def question(message, version):
    return {"expected_lock_version": version, "input": {"mode": "natural_language", "message": message}}


def test_visible_then_revoked_history_and_retries(env: AppEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    app, clients, ids = env
    submission_id, _, _, submitted_response = submitted(env)
    decision = post(
        clients["teacher"],
        f"/api/v1/submissions/{submission_id}/decision",
        {
            "expected_lock_version": 2,
            "version_id": submitted_response["version_id"],
            "outcome": "approved",
            "opinion": "材料完整",
        },
    )
    assert decision.status_code == 200, decision.text
    from app.worker import drain
    assert drain(app.state.sessions) >= 1
    teacher = clients["teacher"]
    title = "演示学生一（student1）的材料"
    created = post(teacher, CONVERSATIONS, {"title": title}, "create")
    assert created.status_code == 201, created.text
    assert created.json()["title"] == "成果查询"
    url = f"{CONVERSATIONS}/{created.json()['id']}"
    overview_request = {"expected_lock_version": 0, "input": {"mode": "structured_spec", "spec": {"domain": "paper"}}}
    overview = post_json(teacher, url + "/turns", overview_request, "overview")
    assert overview.status_code == 200, overview.text
    assert overview.json()["result"]["pagination"]["total"] == 1
    assert overview.json()["turn"]["answer"] is None
    parent_id = overview.json()["result"]["query_run_id"]
    drill_url = f"{ROOT}/runs/{parent_id}/drilldown"
    before = teacher.get(url).json()
    surface = overview.json()["turn"]["messages"][0]["createSurface"]["surfaceId"]

    def design(available: dict[str, list[str]]) -> str:
        assert "student_name" in available["fields"]
        return json.dumps({"surfaces": [
            {"component": "Filters", "run": "r1"},
            {"component": "DataTable", "run": "r1", "fields": ["student_name"]},
        ]})

    monkeypatch.setattr(app.state.teacher_query_engine.planner, "render_surface", design)
    assert post(teacher, drill_url, {"operation": "list", "distinct_subject": "student"}).status_code == 422
    people = post_json(teacher, drill_url, {"metric": "paper_student_count"})
    assert people.status_code == 200, people.text
    update = people.json()
    assert update["answer"]["surfaces"][0]["component"] == "Filters"
    assert update["target"] == "detail"
    data, components = update["messages"]
    assert data["updateDataModel"] == {
        "surfaceId": surface, "path": "/detail", "value": [update["result"]["query_run_id"]],
    }
    assert components["updateComponents"]["surfaceId"] == surface
    assert {node["component"] for node in components["updateComponents"]["components"]} == {
        "Filters", "DataTable", "Visual", "Region",
    }
    result = people.json()["result"]
    assert result["items"][0]["student_id"] == ids["student1"]
    assert result["turn_id"] is None
    detail = post_json(teacher, f"{ROOT}/runs/{result['query_run_id']}/drilldown",
                  {"metric": "paper_record_count"})
    assert detail.json()["result"]["items"][0]["submission_id"] == submission_id
    assert teacher.get(url).json() == before
    assert post(clients["manager"], drill_url, {"metric": "paper_record_count"}).status_code == 404
    portrait_request = {"expected_lock_version": 1, "input": {"mode": "structured_spec", "spec": {
        "domain": "paper", "operation": "portrait", "include": ["portrait"],
        "filters": [{"field": "student_name", "value": "演示学生一"}],
    }}}
    portrait = post(teacher, url + "/turns", portrait_request, "portrait")
    assert portrait.status_code == 200, portrait.text
    assert portrait.json()["result"]["portrait"]["student_id"] == ids["student1"]
    run_url = f"{ROOT}/runs/{portrait.json()['result']['query_run_id']}"
    assert clients["manager"].get(url).status_code == 404
    assert clients["manager"].get(run_url).status_code == 404
    with app.state.sessions.begin() as session:
        conversation = session.get(QueryConversation, created.json()["id"])
        assert [turn["turn_index"] for turn in conversation.turns_json] == [1, 2]
        records = [
            conversation.active_query_spec, conversation.turns_json,
            *[row.applied_query for row in session.scalars(select(QueryRun))],
            *[row.response for row in session.scalars(select(Idempotency).where(
                Idempotency.operation.like("teacher_agent.%")))],
        ]
        stored = json.dumps(records, ensure_ascii=False)
        assert "演示学生一" not in stored and "student1" not in stored
        link = session.scalar(select(Supervision).where(Supervision.teacher_id == ids["teacher"],
                                                        Supervision.student_id == ids["student1"]))
        link.valid_to = "2000-01-01"
    history = teacher.get(url)
    assert history.status_code == 200, history.text
    for value in ("演示学生一", "student1", ids["student1"], portrait.json()["result"]["query_run_id"]):
        assert value not in history.text
    assert history.json()["latest_result"] is None
    assert history.json()["active_query"] is None
    assert history.json()["turns"][1]["access_revoked"]
    assert history.json()["turns"][1]["run_id"] is None and history.json()["turns"][1]["run_ids"] == []
    assert teacher.get(run_url).status_code == 404
    assert post(teacher, drill_url, {"metric": "paper_record_count"}).status_code == 404
    assert post(teacher, url + "/turns", portrait_request, "portrait").status_code == 404
    drill = {"expected_lock_version": 2, "input": {"mode": "drilldown_patch",
             "parent_run_id": portrait.json()["result"]["query_run_id"], "patch": {"operation": "list"}}}
    assert post(teacher, url + "/turns", drill).status_code == 404
    after = post(teacher, url + "/turns", overview_request, "overview")
    assert after.status_code == 404
    assert history.json()["turns"][0]["access_revoked"]
    assert teacher.get(f"{ROOT}/runs/{overview.json()['result']['query_run_id']}").status_code == 404
    fresh = post(teacher, url + "/turns", {**overview_request, "expected_lock_version": 2}, "fresh")
    assert fresh.status_code == 200
    assert fresh.json()["result"]["pagination"]["total"] == 0
    assert teacher.get(CONVERSATIONS).json()[0]["turn_count"] == 3


def test_structured_query_requires_parent_owned_by_current_teacher(env):
    app, _, ids = env
    engine = app.state.teacher_query_engine
    with app.state.sessions() as session:
        teacher = ActorContext.from_user(session.get(User, ids["teacher"]))
        manager = ActorContext.from_user(session.get(User, ids["manager"]))
    parent = engine.execute_spec(teacher, PaperQuerySpec())
    spec = PaperQuerySpec(operation="list")
    with pytest.raises(ResourceNotFoundError):
        engine.execute_spec(manager, spec, parent_run_id=parent.query_run_id)
    child = engine.execute_spec(teacher, spec, parent_run_id=parent.query_run_id)
    with app.state.sessions() as session:
        run = session.get(QueryRun, child.query_run_id)
        assert run.parent_run_id == parent.query_run_id
        assert run.teacher_id == ids["teacher"]
        assert session.scalar(select(func.count()).select_from(QueryRun)) == 2


def test_same_key_race_and_conflicting_turns(env):
    app, clients, _ = env
    teacher = clients["teacher"]
    cid = post(teacher, CONVERSATIONS, {}).json()["id"]
    url = f"{CONVERSATIONS}/{cid}/turns"
    body = {"expected_lock_version": 0, "input": {"mode": "structured_spec", "spec": {
        "domain": "paper", "group_by": ["publication_status"],
        "time_range": {"from": "2026-01-01", "to": "2026-12-31", "field": "status_date"},
    }}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: post(teacher, url, body, "same-key"), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json()["turn"]["id"] == responses[1].json()["turn"]["id"]
    assert responses[0].json()["result"]["applied_query"]["group_by"] == ["publication_status"]
    mismatch = post(teacher, url, question("只看博士", 1), "same-key")
    assert mismatch.status_code == 409
    body = {"expected_lock_version": 1, "input": {"mode": "drilldown_patch",
            "parent_run_id": responses[0].json()["result"]["query_run_id"],
            "patch": {"set_filters": [{"field": "degree", "value": "博士"}]}}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda key: post(teacher, url, body, key), ["second", "third"]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    followup = next(response for response in responses if response.status_code == 200).json()
    followup_query = followup["result"]["applied_query"]
    assert followup_query["time_range"] == {
        "from": "2026-01-01",
        "to": "2026-12-31",
        "field": "status_date",
    }
    assert followup_query["group_by"] == ["publication_status"]
    assert followup_query["filters"] == [{
        "field": "degree",
        "operator": "eq",
        "value": "博士",
    }]
    with app.state.sessions() as session:
        stored = session.get(QueryConversation, cid)
        assert stored.turn_count == stored.lock_version == len(stored.turns_json) == 2
        assert [item["turn_index"] for item in stored.turns_json] == [1, 2]
        assert session.scalar(select(func.count()).select_from(QueryRun)) == 2


def test_replay_sees_turn_committed_after_conversation_was_loaded(env: AppEnv) -> None:

    app, clients, ids = env
    teacher = clients["teacher"]
    cid = post(teacher, CONVERSATIONS, {}).json()["id"]
    with app.state.sessions() as reader:
        user = reader.get(User, ids["teacher"])
        cached = reader.get(QueryConversation, cid)
        assert cached.turns_json == []
        result = post(teacher, f"{CONVERSATIONS}/{cid}/turns", {"expected_lock_version": 0, "input": {
            "mode": "structured_spec", "spec": {"domain": "paper"}}}, "overlap")
        assert result.status_code == 200
        receipt = reader.scalar(select(Idempotency).where(Idempotency.operation == f"teacher_agent.turn/{cid}"))
        replay = app.state.teacher_query_engine._replay_turn(reader, user, cid, receipt.response)
        assert replay.turn.id == result.json()["turn"]["id"]


def test_receipt_replays_only_within_its_conversation(env: AppEnv) -> None:
    app, clients, _ = env
    teacher = clients["teacher"]
    first, second = [post(teacher, CONVERSATIONS, {}).json()["id"] for _ in range(2)]
    paths = [f"{CONVERSATIONS}/{ident}/turns" for ident in (first, second)]
    body = {"expected_lock_version": 0, "input": {"mode": "structured_spec", "spec": {"domain": "paper"}}}
    one, two = [post(teacher, path, body, "turn").json() for path in paths]
    assert post(teacher, paths[0], body, "turn").json()["turn"]["id"] == one["turn"]["id"]
    with app.state.sessions.begin() as session:
        receipt = session.scalar(select(Idempotency).where(Idempotency.operation == f"teacher_agent.turn/{first}"))
        receipt.response = {"turn_id": two["turn"]["id"]}
    assert post(teacher, paths[0], body, "turn").status_code == 404
    assert post(teacher, paths[1], body, "turn").json()["turn"]["id"] == two["turn"]["id"]


def test_history_hides_stale_embedded_run_references(env):
    app, clients, _ = env
    teacher = clients["teacher"]
    conversation_id = post(teacher, CONVERSATIONS, {}).json()["id"]
    path = f"{CONVERSATIONS}/{conversation_id}"
    body = {"expected_lock_version": 0, "input": {"mode": "structured_spec", "spec": {"domain": "paper"}}}
    turn = post(teacher, path + "/turns", body, "turn").json()["turn"]
    with app.state.sessions.begin() as session:
        session.delete(session.get(QueryRun, turn["run_id"]))
    history = teacher.get(path).json()
    historical_turn = history["turns"][0]
    assert historical_turn["id"] == turn["id"]
    assert historical_turn["run_id"] is None and historical_turn["run_ids"] == []
    assert history["latest_result"] is None and history["latest_results"] == []
    assert post(teacher, path + "/turns", body, "turn").status_code == 404


def test_structured_ambiguity_keeps_no_run_or_candidate_data_in_history(env: AppEnv) -> None:
    app, clients, ids = env
    with app.state.sessions.begin() as session:
        for username in ("student1", "student2"):
            session.get(User, ids[username]).name = "同名合成学生"
    teacher = clients["teacher"]
    conversation_id = post(teacher, CONVERSATIONS, {}).json()["id"]
    path = f"{CONVERSATIONS}/{conversation_id}"
    body = {"expected_lock_version": 0, "input": {"mode": "structured_spec", "spec": {
        "domain": "paper", "operation": "portrait",
        "filters": [{"field": "student_name", "value": "同名合成学生"}],
    }}}
    initial = post(teacher, path + "/turns", body, "ask").json()
    assert initial["results"] == initial["turn"]["run_ids"] == []
    choice = initial["turn"]["clarification"]["selection_query"]
    assert choice["operation"] == "portrait"
    assert choice["filters"] == [{"field": "student_id", "operator": "eq", "value": "selected-student"}]
    assert {item["student_id"] for item in initial["result"]["clarification"]["student_candidates"]} == {
        ids["student1"], ids["student2"],
    }
    history = teacher.get(path).json()
    replay = post(teacher, path + "/turns", body, "ask").json()
    assert history["turns"][0]["id"] == replay["turn"]["id"] == initial["turn"]["id"]
    for view in (history["latest_result"], replay["result"]):
        assert view["status"] == "clarification_needed"
        assert view["clarification"]["selection_query"] == choice
        assert {c["student_id"] for c in view["clarification"]["student_candidates"]} == {
            ids["student1"], ids["student2"],
        }
    with app.state.sessions.begin() as session:
        stored = session.get(QueryConversation, conversation_id)
        assert stored.turns_json[0]["resolved_query_spec"] is None
        serialized = json.dumps(stored.turns_json, ensure_ascii=False)
        assert all(value not in serialized for value in ("同名合成学生", ids["student1"], ids["student2"]))
        assert session.scalar(select(func.count()).select_from(QueryRun)) == 0
        session.scalar(select(Supervision).where(
            Supervision.teacher_id == ids["teacher"], Supervision.student_id == ids["student2"],
        )).valid_to = "2000-01-01"
    refreshed = teacher.get(path).json()["latest_result"]
    retried = post(teacher, path + "/turns", body, "ask").json()["result"]
    for view in (refreshed, retried):
        assert [c["student_id"] for c in view["clarification"]["student_candidates"]] == [ids["student1"]]


def test_sessions_roles_no_store_and_archive(env: AppEnv) -> None:
    app, clients, _ = env
    cases: list[tuple[Client, int]] = [
        (TestClient(app), 401), (clients["student1"], 403),
        (clients["operator"], 403), (clients["manager"], 200),
    ]
    for client, status in cases:
        result = client.get(ROOT + "/schemas")
        assert result.status_code == status
        assert result.headers["Cache-Control"] == "no-store"
    teacher = clients["teacher"]
    cid = post(teacher, CONVERSATIONS, {}).json()["id"]
    url = f"{CONVERSATIONS}/{cid}"
    assert teacher.delete(url).status_code == 204
    assert teacher.get(CONVERSATIONS).json() == []
    assert post(teacher, url + "/turns", question("查看论文", 0)).status_code == 409
    teacher.headers.pop("X-CSRF-Token")
    denied = post_json(teacher, CONVERSATIONS, {})
    assert denied.status_code == 403
    assert denied.headers["Cache-Control"] == "no-store"


def test_pi_reply_redacts_literal_text_and_preserves_query_context(env: AppEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.teacher_agent.api import _ConfiguredPlanner
    from test_teacher_agent_mcp import rpc
    from test_teacher_agent_tools import fact_answer, text_answer, tool_result

    _, clients, _ = env
    teacher = clients["teacher"]
    sent: list[PlannerInput] = []
    greeting = "你好！我可以帮你查论文。"

    def analyze(self: _ConfiguredPlanner, request: PlannerInput, issue_token: Callable[[], str]) -> str:
        sent.append(request)
        token = issue_token()
        if request.user_message == "你好":
            return text_answer(greeting)
        response = rpc(teacher, "tools/call", headers={"Authorization": f"Bearer {token}"}, params={
            "name": "query_papers",
            "arguments": {"spec": {"filters": [{"field": "degree", "value": "博士"}]}},
        })
        assert tool_result(response)["run"] == "r1"
        return fact_answer("paper_record_count")

    monkeypatch.setattr(_ConfiguredPlanner, "mode", "pi")
    monkeypatch.setattr(_ConfiguredPlanner, "analyze", analyze)
    created = post_json(teacher, CONVERSATIONS, {})
    url = f"{CONVERSATIONS}/{created.json()['id']}"
    query = post_json(teacher, url + "/turns", question("今年博士生已发表论文", 0))
    assert query.status_code == 200, query.text
    assert query.json()["result"]["applied_query"]["filters"][0]["value"] == "博士"
    reply_request = question("你好", 1)
    reply = post_json(teacher, url + "/turns", reply_request, "hello")
    assert reply.status_code == 200, reply.text
    assert reply.json()["result"]["status"] == "chat_reply"
    assert reply.json()["results"] == []
    turn = reply.json()["turn"]
    assert turn["answer"]["blocks"][0]["text"] == greeting
    assert turn.get("assistant_message") is None and turn["clarification"] is None
    replay = post_json(teacher, url + "/turns", reply_request, "hello").json()
    history = teacher.get(url).json()
    assert len(sent) == 2
    assert history["turns"][-1] == replay["turn"]
    assert replay["turn"]["id"] == turn["id"] and replay["turn"]["answer"] is None
    assert greeting not in json.dumps([history, replay], ensure_ascii=False)
    assert history["active_query"] == query.json()["result"]["applied_query"]
    followup = post_json(teacher, url + "/turns", question("再看看博士生的论文", 2))
    assert followup.status_code == 200, followup.text
    context = sent[-1].history
    assert [entry["question"] for entry in context] == ["今年博士生已发表论文", "你好"]
    assert context[0]["queries"][0]["filters"][0]["value"] == "博士"
    assert context[1]["queries"] == []
    assert greeting not in json.dumps(context, ensure_ascii=False)
    assert sent[-1].previous_spec is not None
    assert sent[-1].previous_spec.filters[0].value == "博士"
