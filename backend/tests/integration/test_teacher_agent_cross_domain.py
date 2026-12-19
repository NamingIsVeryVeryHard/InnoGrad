"""Exercise the same teacher queries through session and turn grants."""

import json

import pytest

from app.access import relation
from app.db import QueryConversation, User
from test_assessments import make_task, scholarship, submit
from test_dsh_achievement_queries import fixture_form, submit_record
from test_teacher_agent_conversations import CONVERSATIONS
import test_teacher_agent_tools as tools
from test_teacher_agent_tools import tool_result
from test_workflow import post

agent, clock, env = tools.agent, tools.clock, tools.env


def test_student_filters_apply_to_both_clients_before_totals_and_paging(agent, env):
    task = make_task(env, "scholarship")
    submit(env, task, "scholarship", name="student2", form=scholarship(title="荣誉奖"))
    submit_record(env, "competition", fixture_form("competition", "competition-and-exchange/competition-valid.json"), None)
    login = agent.teacher.cookies["session"]
    first = agent.ids["student1"]
    second = agent.ids["student2"]
    pending = {"review_status": "pending_review"}

    for name in ("list_software_copyrights", "list_academic_exchanges", "list_research_projects",
                 "list_papers", "summarize_papers"):
        tool_result(agent.query(login, name=name, student_id=first))

    def analyze(token):
        for grant in (token, login):
            for student, total in [(first, 1), (second, 0)]:
                data = tool_result(agent.query(grant, name="list_competitions", student_id=student, **pending))
                assert data["pagination"]["total"] == total
                assert all(row["student_id"] == student for row in data["items"])
            data = tool_result(agent.query(grant, name="list_scholarships", student_name="演示学生一"))
            assert data["pagination"]["total"] == 0
        view = tool_result(agent.query(token, name="summarize_scholarships", student_id=first))
        assert view["metrics"]["application_count"] == 0
        group = tool_result(agent.query(token, name="summarize_scholarships", all_students=True))
        assert group["metrics"]["application_count"] == 1
        assert group["drilldowns"]["application_count"]["arguments"]["all_students"] is True
        return json.dumps({"blocks": [{
            "type": "Fact", "run": view["run"], "metric": "application_count",
            "compare_run": group["run"], "operation": "difference",
        }]})

    response = agent.ask(analyze, message="演示学生一的申请和全组相比如何？也比较两位学生的待审竞赛。")
    assert response.status_code == 200, response.text
    assert response.json()["results"][-2]["applied_query"]["filters"][0]["value"] == first


def test_mentioning_student_does_not_implicitly_filter_scholarships(agent, env):
    task = make_task(env, "scholarship")
    submit(env, task, "scholarship", name="student2", form=scholarship(title="荣誉奖"))

    def analyze(token):
        unfiltered = tool_result(agent.query(token, name="list_scholarships"))
        assert unfiltered["pagination"]["total"] == 1
        assert unfiltered["items"][0]["student_id"] == agent.ids["student2"]
        return tools.fact_answer("application_count")

    response = agent.ask(analyze, message="演示学生一和全组相比如何？")
    assert response.status_code == 200, response.text
    assert response.json()["result"]["applied_query"]["filters"] == []


def test_named_student_can_be_compared_to_multi_dimension_paper_totals(agent):
    def analyze(token):
        spec = {"group_by": ["publication_status", "degree"]}
        total = tool_result(agent.query(token, spec=spec, all_students=True))
        assert "paper_record_count" in total["metrics"]
        spec["filters"] = [{"field": "student_name", "value": "演示学生一"}]
        student = tool_result(agent.query(token, spec=spec))
        assert student["run"] == "r2"
        conflict = tool_result(agent.query(token, spec=spec, all_students=True), is_error=True)
        assert conflict["code"] == "RETRYABLE_TOOL_INPUT"
        return tools.fact_answer("paper_record_count", "paper_record_count")

    response = agent.ask(analyze, message="演示学生一和全组的论文按状态和学位分组比较")
    assert response.status_code == 200, response.text
    group, selected = response.json()["results"]
    assert group["applied_query"]["filters"] == []
    assert selected["applied_query"]["filters"][0]["value"] == agent.ids["student1"]


def test_scholarship_breakdown_and_drilldown_survive_both_clients(agent, env):
    task = make_task(env, "scholarship")
    submit(env, task, "scholarship", form=scholarship(title="荣誉奖"))

    def analyze(token):
        for grant in (token, agent.teacher.cookies["session"]):
            summary = tool_result(agent.query(grant, name="summarize_scholarships", group_by="title",
                                              student_id=agent.ids["student1"]))
            group, = summary["breakdown"]
            assert group["label"] == "荣誉奖"
            assert group["tasks"][0]["task_id"] == task
            target = group["drilldown"]
            assert target["arguments"]["student_id"] == agent.ids["student1"]
            listed = tool_result(agent.query(grant, name=target["tool"], **target["arguments"]))
            assert listed["pagination"]["total"] == 1
            students = tool_result(agent.query(grant, name="list_scholarships", subject="student"))
            assert students["items"][0]["applications"][0]["title"] == "荣誉奖"
        return tools.fact_answer("application_count")

    response = agent.ask(analyze, message="奖学金按标题分组")
    assert response.status_code == 200, response.text


def test_drilldown_requires_a_query_in_every_domain(agent):
    for domain in ("paper", "scholarship", "competition"):
        conversation = post(agent.teacher, CONVERSATIONS, {"domain": domain}).json()
        path = f"{CONVERSATIONS}/{conversation['id']}"
        response = post(agent.teacher, path + "/turns", {"input": {"mode": "drilldown_patch", "patch": {"page": 2}}})
        assert response.status_code == 422, response.text
        assert "请先选择要筛选的查询结果" in response.text
        assert agent.teacher.get(path).json()["turns"] == []


def test_application_turn_becomes_parent_of_next_page(agent):
    path = f"{CONVERSATIONS}/{agent.conversation}"
    for spec in ({"domain": "paper"}, {"domain": "scholarship", "source": "applications", "operation": "list"}):
        response = post(agent.teacher, path + "/turns", {"input": {"mode": "structured_spec", "spec": spec}})
        assert response.status_code == 200, response.text
    assert agent.teacher.get(path).json()["conversation"]["active_domain"] == "scholarship"
    response = post(agent.teacher, path + "/turns", {"input": {"mode": "drilldown_patch", "patch": {"page": 2}}})
    assert response.status_code == 200, response.text
    query = response.json()["result"]["applied_query"]
    assert (query["domain"], query["page"]) == ("scholarship", 2)


def test_obsolete_archive_filter_does_not_break_history_or_new_turns(agent):
    path = f"{CONVERSATIONS}/{agent.conversation}"
    with agent.sessions.begin() as session:
        session.get(QueryConversation, agent.conversation).active_query_spec = {
            "domain": "competition", "basis": "current_effective_archives",
            "filters": [{"field": "review_status", "value": "approved"}],
        }
    history = agent.teacher.get(path)
    assert history.status_code == 200 and history.json()["active_query"] is None
    response = post(agent.teacher, path + "/turns", {
        "input": {"mode": "structured_spec", "spec": {"domain": "competition", "basis": "submitted_latest",
                                                        "filters": [{"field": "review_status", "value": "approved"}]}},
    })
    assert response.status_code == 200 and response.json()["result"]["status"] == "ok"


def test_clarification_replay_redacts_model_text_and_preserves_question(agent):
    path = f"{CONVERSATIONS}/{agent.conversation}"
    message = "请明确要查询的奖学金批次。"
    question = "查哪期奖学金？"
    response = agent.ask(lambda _: tools.text_answer(message, "clarification"), message=question)
    assert response.json()["turn"]["answer"]["blocks"][0]["text"] == message
    replay = agent.ask(lambda _: pytest.fail("duplicate planner call"), message=question).json()
    for body in (replay, agent.teacher.get(path).json()):
        turn = body["turn"] if "turn" in body else body["turns"][-1]
        assert turn["user_message"] == question
        assert turn["status"] == "clarification_needed"
        assert message not in json.dumps(body, ensure_ascii=False)


def test_ambiguous_name_keeps_the_domain_and_rechecks_visible_students(agent, monkeypatch):
    with agent.sessions.begin() as session:
        for key in ("student1", "student2"):
            session.get(User, agent.ids[key]).name = "同名学生"

    def analyze(token):
        view = tool_result(agent.query(token, name="list_scholarships", student_name="同名学生", review_status="approved"))
        assert view["code"] == "CLARIFICATION_NEEDED"
        return tools.text_answer("请选择学生。", "clarification")

    response = agent.ask(analyze, message="同名学生申请了哪些奖学金？")
    turn = response.json()["turn"]
    assert "画像" not in turn["clarification"]["message"]
    assert "奖学金" in turn["user_message"]
    assert turn["clarification"]["selection_query"]["domain"] == "scholarship"
    assert turn["clarification"]["selection_query"]["filters"][0]["value"] == "selected-student"
    assert len(turn["clarification"]["student_candidates"]) == 2
    path = f"{CONVERSATIONS}/{agent.conversation}"
    assert agent.teacher.get(path).json()["turns"][-1]["clarification"] == turn["clarification"]
    with agent.sessions.begin() as session:
        stored = json.dumps(session.get(QueryConversation, agent.conversation).turns_json, ensure_ascii=False)
        assert all(key not in stored for key in ("同名学生", agent.ids["student1"], agent.ids["student2"]))
        relation(session, agent.ids["teacher"], agent.ids["student2"]).valid_to = "2000-01-01"
    replay = agent.ask(analyze, message="同名学生申请了哪些奖学金？").json()
    for result in (replay["result"], agent.teacher.get(path).json()["latest_result"]):
        assert [entry["student_id"] for entry in result["clarification"]["student_candidates"]] == [
            agent.ids["student1"],
        ]
    with monkeypatch.context() as rotated:
        rotated.setattr("app.teacher_agent.conversation._CANDIDATE_KEY", b"rotated-key")
        prompt = agent.teacher.get(path).json()["latest_result"]["clarification"]
        assert prompt["student_candidates"] == [] and not prompt.get("selection_query")
    choice = replay["turn"]["clarification"]["selection_query"]
    choice["filters"][0]["value"] = agent.ids["student1"]
    selected = post(agent.teacher, path + "/turns", {"input": {"mode": "structured_spec", "spec": choice}})
    assert selected.status_code == 200, selected.text
    query = selected.json()["result"]["applied_query"]
    assert query["domain"] == "scholarship" and query["filters"] == choice["filters"]
    assert query["application_filters"] == {"review_status": "approved"}
