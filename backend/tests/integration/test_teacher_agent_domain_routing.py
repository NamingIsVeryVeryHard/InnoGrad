import pytest
from sqlalchemy import func, select

from app.db import Audit, Idempotency, QueryConversation, QueryRun, uid
from app.teacher_agent.contract import ScholarshipQuerySpec
from test_assessments import make_task, scholarship, submit
from test_teacher_agent_conversations import CONVERSATIONS, ROOT, question
import test_teacher_agent_tools as tools
from test_teacher_agent_tools import assert_persisted, fact_answer, text_answer, tool_result
from test_workflow import post

agent, clock, env = tools.agent, tools.clock, tools.env


SCHOLARSHIP_TURN = {
    "expected_lock_version": 0,
    "input": {"mode": "structured_spec", "spec": {"domain": "scholarship"}},
}
UNSUPPORTED_DOMAIN_NOTICE = "当前对话暂不支持这类查询。"


def execution_counts(session):
    return (
        session.scalar(select(func.count()).select_from(QueryRun)),
        session.scalar(select(func.count()).select_from(Audit).where(Audit.action == "teacher_agent.query")),
    )


def check_unsupported_scholarship_turn(turn, result, results):
    assert turn["status"] == result["status"] == "unsupported_domain"
    assert turn["id"] == result["turn_id"]
    assert not turn["access_revoked"]
    assert turn["run_ids"] == results == result["items"] == result["sources"] == []
    assert turn["run_id"] is result["query_run_id"] is None
    assert turn["resolved_query"] is result["applied_query"] is None
    assert turn["clarification"] == result["clarification"] == {
        "message": UNSUPPORTED_DOMAIN_NOTICE, "suggestions": [], "student_candidates": [],
    }


@pytest.mark.parametrize("role", ["teacher", "manager"])
def test_structured_scholarship_retains_notice_without_execution(env, role):
    app, clients, _ = env
    actor = clients[role]
    created = post(actor, CONVERSATIONS, {})
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    path = f"{CONVERSATIONS}/{conversation_id}"

    response = post(actor, f"{path}/turns", SCHOLARSHIP_TURN, "scholarship")
    assert response.status_code == 200, response.text
    initial = response.json()
    check_unsupported_scholarship_turn(initial["turn"], initial["result"], initial["results"])
    assert initial["result"]["conversation_id"] == conversation_id
    assert initial["turn"]["input_mode"] == "structured_spec"
    assert initial["conversation_lock_version"] == 1
    with app.state.sessions() as session:
        assert execution_counts(session) == (0, 0)

    replay = post(actor, f"{path}/turns", SCHOLARSHIP_TURN, "scholarship")
    history = actor.get(path)
    assert replay.status_code == history.status_code == 200
    assert replay.json() == initial
    detail = history.json()
    assert detail["active_query"] is None
    assert detail["conversation"]["turn_count"] == detail["conversation"]["lock_version"] == 1
    assert detail["turns"] == [initial["turn"]]
    assert detail["latest_result"] == initial["result"]
    assert detail["latest_results"] == []
    with app.state.sessions() as session:
        assert execution_counts(session) == (0, 0)
        assert session.scalar(select(Audit.object_id).where(Audit.action == "teacher_agent.turn")) == initial["turn"]["id"]

    paper = {"expected_lock_version": 1, "input": {"mode": "structured_spec", "spec": {"domain": "paper"}}}
    executed = post(actor, f"{path}/turns", paper, "paper")
    assert executed.status_code == 200, executed.text
    body = executed.json()
    card, = body["results"]
    run_id = card["query_run_id"]
    assert card["status"] == "ok" and card["pagination"]["total"] == 0
    assert run_id and body["turn"]["run_ids"] == [run_id]
    retry = post(actor, f"{path}/turns", paper, "paper")
    run = actor.get(f"{ROOT}/runs/{run_id}")
    reopened = actor.get(path)
    assert retry.status_code == run.status_code == reopened.status_code == 200
    assert [item["query_run_id"] for item in retry.json()["results"]] == [run_id]
    assert run.json()["query_run_id"] == run_id and run.json()["pagination"]["total"] == 0
    assert reopened.json()["turns"][0] == initial["turn"]
    assert [item["query_run_id"] for item in reopened.json()["latest_results"]] == [run_id]
    with app.state.sessions() as session:
        assert execution_counts(session) == (1, 1)


def test_legacy_structured_scholarship_receipt_keeps_history_without_result_cards(env):
    app, clients, ids = env
    teacher = clients["teacher"]
    created = post(teacher, CONVERSATIONS, {})
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    path = f"{CONVERSATIONS}/{conversation_id}"
    response = post(teacher, f"{path}/turns", SCHOLARSHIP_TURN, "legacy")
    assert response.status_code == 200, response.text
    original = response.json()["turn"]
    spec = ScholarshipQuerySpec().model_dump(mode="json", by_alias=True)
    run_id = original["run_id"] or uid()
    with app.state.sessions.begin() as session:
        conversation = session.get(QueryConversation, conversation_id)
        if original["run_id"] is None:
            stamp = original["created_at"]
            conversation.turns_json = [
                {**conversation.turns_json[0], "run_ids": [run_id], "resolved_query_spec": spec},
            ]
            session.add(QueryRun(
                id=run_id, teacher_id=ids["teacher"], conversation_id=conversation_id, turn_id=original["id"],
                domain=spec["domain"], operation=spec["operation"], basis=spec["basis"], applied_query=spec,
                scope_digest=conversation.scope_digest_snapshot, scope_size=conversation.scope_size_snapshot,
                data_as_of=stamp, created_at=stamp, result_version=response.json()["result"]["schema_version"],
                metric_receipt={}, source_refs=[],
            ))
            session.add(Audit(actor_id=ids["teacher"], action="teacher_agent.query", object_id=run_id))
        stored_turns = conversation.turns_json
        receipt = session.scalar(select(Idempotency).where(
            Idempotency.operation == f"teacher_agent.turn/{conversation_id}", Idempotency.key == "legacy",
        ))
        receipt_id = receipt.id
        assert receipt.response == {"turn_id": original["id"]}

    retry = post(teacher, f"{path}/turns", SCHOLARSHIP_TURN, "legacy")
    reopened = teacher.get(path)
    assert retry.status_code == reopened.status_code == 200
    body, detail = retry.json(), reopened.json()
    check_unsupported_scholarship_turn(body["turn"], body["result"], body["results"])
    assert body["turn"]["id"] == original["id"]
    assert body["turn"]["created_at"] == original["created_at"]
    assert detail["turns"] == [body["turn"]]
    assert detail["latest_result"] == body["result"] and detail["latest_results"] == []

    legacy_url = f"{ROOT}/runs/{run_id}"
    old_run = teacher.get(legacy_url)
    assert old_run.status_code == 200 and old_run.json()["query_run_id"] == run_id
    assert old_run.json()["status"] == "unsupported_domain"
    assert old_run.json()["clarification"]["message"] == UNSUPPORTED_DOMAIN_NOTICE
    assert clients["manager"].get(legacy_url).status_code == 404
    with app.state.sessions() as session:
        assert execution_counts(session) == (1, 1)
        assert session.get(QueryRun, run_id).applied_query == spec
        assert session.get(QueryConversation, conversation_id).turns_json == stored_turns
        assert session.get(Idempotency, receipt_id).response == {"turn_id": original["id"]}


@pytest.mark.parametrize("ongoing", [False, True])
def test_scholarship_query_survives_refresh_and_retry(env, agent, ongoing):
    task = make_task(env, "scholarship")
    submit(env, task, "scholarship", form=scholarship(title="国家奖学金"))
    path = f"{CONVERSATIONS}/{agent.conversation}"
    previous = None

    def papers(token):
        tool_result(agent.query(token, spec={"group_by": ["stage"]}))
        return fact_answer("paper_record_count")

    if ongoing:
        previous = agent.ask(papers, key="papers", message="按阶段统计论文").json()
        assert previous["result"]["status"] == "ok"

    def summarize(token):
        view = tool_result(agent.query(token, name="summarize_scholarships"))
        assert view["run"] == "r1"
        return fact_answer("application_count")

    version = int(ongoing)
    message = "查看奖学金申请情况"
    response = agent.ask(summarize, message=message, version=version)
    assert response.status_code == 200, response.text
    initial = response.json()
    card, = initial["results"]
    run_id = card["query_run_id"]
    assert card["status"] == "ok"
    assert card["applied_query"]["domain"] == "scholarship"
    assert initial["turn"]["run_ids"] == [run_id]
    fact, = initial["turn"]["answer"]["blocks"]
    assert (fact["type"], fact["run"], fact["metric"]) == ("Fact", "r1", "application_count")
    counts = {metric["key"]: metric["value"] for metric in card["summary"]["metrics"]}
    assert counts["application_count"] == counts["applicant_count"] == 1

    history = agent.teacher.get(path)
    replay = post(agent.teacher, path + "/turns", question(message, version), "ask")
    assert history.status_code == replay.status_code == 200
    detail = history.json()
    assert detail["turns"][-1] == replay.json()["turn"] == initial["turn"]
    assert detail["active_query"] == card["applied_query"]
    assert len(detail["turns"]) == version + 1
    for results in (detail["latest_results"], replay.json()["results"]):
        result, = results
        assert result["query_run_id"] == run_id
        assert result["summary"]["metrics"] == card["summary"]["metrics"]
    if previous:
        assert detail["turns"][0] == previous["turn"]
        run = agent.teacher.get(f"{ROOT}/runs/{previous['turn']['run_id']}")
        assert run.status_code == 200, run.text
        assert run.json()["applied_query"] == previous["result"]["applied_query"]
    assert_persisted(agent, turns=version + 1, runs=version + 1)


@pytest.mark.parametrize("kind,status", [("clarification", "clarification_needed"), ("unsupported", "unsupported_domain")])
def test_unconfirmed_query_keeps_evidence_without_changing_active_scope(agent, kind, status):
    def confirmed(token):
        tool_result(agent.query(token, name="summarize_papers", year=2025))
        return fact_answer("paper_record_count")

    def pending(token):
        tool_result(agent.query(token, name="list_papers", year=2026))
        return text_answer("请补充查询范围。", kind)

    first = agent.ask(confirmed, key="first").json()
    current = agent.ask(pending, key="unconfirmed", version=1).json()
    retry = agent.ask(lambda _: pytest.fail("replayed via planner"), key="unconfirmed", version=1).json()
    history = agent.teacher.get(f"{CONVERSATIONS}/{agent.conversation}").json()
    for turn in (current["turn"], retry["turn"], history["turns"][-1]):
        assert turn["status"] == status
        assert turn["clarification"]
        assert turn["run_ids"] == [current["result"]["query_run_id"]]
    assert history["active_query"] == first["result"]["applied_query"]
    assert history["latest_results"] == retry["results"] == current["results"]


def test_pi_can_query_papers_and_scholarships_in_one_turn(agent):
    def analyze(token):
        papers = tool_result(agent.query(token, spec={
            "operation": "list", "filters": [{"field": "title", "value": "奖学金"}],
        }))
        scholarships = tool_result(agent.query(token, name="summarize_scholarships"))
        assert (papers["run"], scholarships["run"]) == ("r1", "r2")
        return fact_answer("paper_record_count", "application_count")

    response = agent.ask(analyze, message="列出标题包含奖学金的论文，也看看奖学金申请情况")
    assert response.status_code == 200, response.text
    body = response.json()
    papers, scholarships = body["results"]
    assert papers["applied_query"]["domain"] == "paper"
    assert scholarships["applied_query"]["domain"] == "scholarship"
    assert body["turn"]["run_ids"] == [papers["query_run_id"], scholarships["query_run_id"]]
    assert [(block["run"], block["metric"]) for block in body["turn"]["answer"]["blocks"]] == [
        ("r1", "paper_record_count"), ("r2", "application_count"),
    ]
    for card, key in [(papers, "paper_record_count"), (scholarships, "application_count")]:
        assert {m["key"]: m["value"] for m in card["summary"]["metrics"]}[key] == 0
    assert_persisted(agent, turns=1, runs=2)


def test_pi_can_clarify_an_award_question_without_querying_applications(agent):
    message = "获得国家奖学金的学生发表了哪些论文？"
    clarification = "请明确要查询的学生范围。"
    response = agent.ask(lambda _: text_answer(clarification, "clarification"), message=message)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["turn"]["status"] == "clarification_needed"
    assert body["turn"]["run_ids"] == body["results"] == []
    assert body["turn"]["answer"]["kind"] == "clarification"
    assert body["turn"]["answer"]["blocks"][0]["text"] == clarification
    assert_persisted(agent, turns=1, runs=0)


@pytest.mark.parametrize(("message", "value"), [
    ("列出标题包含‘奖学金’的论文", "奖学金"),
    ("列出标题包含奖学金的论文", "奖学金"),
    ("列出标题包含获奖的论文", "获奖"),
    ("列出标题包含获得国家奖学金的学生的论文", "获得国家奖学金的学生"),
    ("查找关于国家奖学金申请的论文", "国家奖学金申请"),
    ("查找关于‘获得国家奖学金的学生’的论文", "获得国家奖学金的学生"),
])
def test_scholarship_search_text_still_reaches_paper_query(agent, message, value):
    title_filter = {"field": "title", "operator": "contains", "value": value}

    def analyze(token):
        tool_result(agent.query(token, spec={"filters": [title_filter]}))
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message=message)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"]["status"] == "ok"
    assert body["result"]["applied_query"]["filters"] == [title_filter]
    assert body["turn"]["run_ids"] == [body["result"]["query_run_id"]]
    assert_persisted(agent, turns=1, runs=1)
