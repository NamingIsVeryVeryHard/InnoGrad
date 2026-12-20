"""Exercise achievement queries through the same conversations and replay API as papers."""

import json

import pytest

from app.teacher_agent.mcp_tools import parse_tool
import test_dsh_achievement_queries as achievements
from test_dsh_achievement_queries import archive, fixture_form, submit_record
from test_patent import APPLICATION
from test_task_references import achievements as archive_fixtures
from test_teacher_agent_conversations import CONVERSATIONS, ROOT, AppEnv, post_json
import test_teacher_agent_tools as tools
from test_teacher_agent_tools import assert_persisted, tool_result

agent, clock, env = tools.agent, tools.clock, tools.env
achievement_case = achievements.achievement_case


def test_patent_list_through_teacher_login_and_chat(agent: tools.Agent, env: AppEnv) -> None:
    original, first = submit_record(env, "patent", APPLICATION, "patent_application")
    archive_fixtures.archive(env, original, first)
    current, second = submit_record(env, "patent", APPLICATION, "patent_application")
    archive_fixtures.archive(env, current, second)
    args = {"year": 2024, "patent_status": "applied"}
    public = tool_result(agent.query(agent.teacher.cookies["session"], name="list_patents", **args))
    assert public["pagination"]["total"] == 1
    item, = public["items"]
    assert item["submission_id"] == current
    assert item["related_submissions"][0]["submission_id"] == original
    assert len(item["files"]) == 2

    def analyze(token: str) -> str:
        view = tool_result(agent.query(token, name="list_patents", **args))
        assert view["metrics"]["patent_record_count"] == 1
        assert view["items"][0]["application_number"] == APPLICATION["application_number"]
        return json.dumps({"blocks": [{"type": "Fact", "run": view["run"], "metric": "patent_record_count"}]})

    reply = agent.ask(analyze, message="2024 年申请的专利有几项？")
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    replay = agent.teacher.get(ROOT + "/runs/" + result["query_run_id"]).raise_for_status().json()
    assert {row["submission_id"] for row in replay["sources"]} == {original, current}


@pytest.mark.parametrize("domain,tool,path,proof,message,date_field", [
    ("software_copyright", "list_software_copyrights", "software-project-submissions/valid-software-registered.json",
     "copyright_certificate", "查询2026年所有已登记的软著", "registration_date"),
    ("research_project", "list_research_projects", "software-project-submissions/valid-research-project-minimal.json",
     None, "查询2026年科研项目", "completion_date"),
    ("competition", "list_competitions", "competition-and-exchange/competition-valid.json",
     None, "列出2026年竞赛获奖情况", "award_date"),
    ("exchange", "list_academic_exchanges", "competition-and-exchange/exchange-modes.json",
     "presentation_proof", "查询2026年学术交流", "activity_date"),
])
def test_achievement_chat(env, agent, domain, tool, path, proof, message, date_field):
    teacher = agent.teacher
    sid, version = submit_record(env, domain, fixture_form(domain, path), proof)
    url = f"{CONVERSATIONS}/{agent.conversation}"
    filters = {"year": 2026}
    if domain == "software_copyright":
        filters["registration_status"] = "registered"

    def ask(text, index, name, **arguments):
        def analyze(token):
            view = tool_result(agent.query(token, name=name, **arguments))
            return json.dumps({"blocks": [{"type": "Text", "text": "查询结果", "runs": [view["run"]]}]})

        response = agent.ask(analyze, key=f"turn-{index}", message=text, version=index)
        assert response.status_code == 200, response.text
        body = response.json()
        card, = body["results"]
        assert body["turn"]["answer"]["blocks"] == [{"type": "Text", "text": "查询结果", "runs": ["r1"]}]
        assert body["turn"]["run_ids"] == [card["query_run_id"]]
        return card

    assert ask(message, 0, tool, **filters)["pagination"]["total"] == 0
    archive(env, sid, version)
    result = ask(message, 1, tool, **filters)
    assert result["applied_query"]["domain"] == domain
    assert result["applied_query"]["time_range"] == {
        "from": "2026-01-01", "to": "2026-12-31", "field": date_field,
    }
    item, = result["items"]
    source, = result["sources"]
    assert item["submission_id"] == sid
    assert item["source_ids"] == [source["source_id"]] == [version["version_id"]]
    assert source["kind"] == domain
    assert bool(source["files"]) == bool(proof)
    assert item["links"]["submission_url"].endswith(sid)
    assert teacher.get(url).json()["conversation"]["active_domain"] == domain
    followup = ask("只看硕士生", 2, tool, **filters, degree="硕士")
    assert followup["pagination"]["total"] == 0
    assert followup["applied_query"]["domain"] == domain
    assert followup["applied_query"]["time_range"] == result["applied_query"]["time_range"]
    assert teacher.get(url).json()["active_query"] == followup["applied_query"]
    replay = ROOT + "/runs/" + result["query_run_id"]
    assert teacher.get(replay).json()["items"] == result["items"]
    assert agent.clients["manager"].get(replay).status_code == 404
    assert ask("查看2026年论文", 3, "list_papers", year=2026)["applied_query"]["domain"] == "paper"
    assert_persisted(agent, turns=4, runs=4)


def test_achievement_metric_drilldowns(
    agent: tools.Agent, env: AppEnv, achievement_case: achievements.AchievementCase,
) -> None:
    domain, _, form, title, date_field, proof = achievement_case
    app, clients, ids = env
    expected: dict[str, set[str]] = {ids["student1"]: set(), ids["student2"]: set()}
    for index, name in enumerate(("student1", "student2", "student1")):
        student_env = app, {**clients, "student1": clients[name]}, ids
        _, version = submit_record(student_env, domain, {**form, title: f"入选成果{index}"}, proof)
        expected[ids[name]].add(version["version_id"])
    submit_record(env, domain, form, proof)

    path = f"{CONVERSATIONS}/{agent.conversation}/turns"

    def turn(mode: str, **params: object):
        response = post_json(agent.teacher, path, {"input": {"mode": mode, **params}})
        assert response.status_code == 200, response.text
        return response.json()["result"]

    spec: dict[str, object] = {
        "domain": domain, "basis": "submitted_latest", "operation": "aggregate", "page_size": 1, "page": 2,
        "time_range": {"field": date_field, "from": "2026-01-01", "to": "2026-12-31"},
        "filters": [{"field": "review_status", "value": "pending_review"}, {"field": "title", "value": "入选成果"}],
    }
    summary = turn("structured_spec", spec=spec)
    metrics = {card["key"]: card for card in summary["summary"]["metrics"]}
    assert metrics[f"{domain}_record_count"]["value"] == 3
    students = metrics[f"{domain}_student_count"]
    assert students["value"] == 2
    first = turn("drilldown_patch", patch=students["drilldown_patch"])
    second = turn("drilldown_patch", patch={"page": 2})
    for number, result in enumerate((first, second), 1):
        assert result["pagination"] == {"page": number, "page_size": 1, "total": 2, "has_more": number == 1}
        item, = result["items"]
        student = item["student_id"]
        versions = expected.pop(student)
        assert item["item_kind"] == "student_summary"
        assert item["links"]["portrait_url"] == f"/api/v1/students/{student}/portrait"
        assert agent.teacher.get(item["links"]["portrait_url"]).status_code == 200
        assert item["matched_record_count"] == len(versions)
        assert item["status_counts"] == {"pending_review": len(versions)}
        assert set(item["source_ids"]) == {source["source_id"] for source in result["sources"]} == versions
        assert all(source["student_id"] == student for source in result["sources"])

    records = next(card for card in second["summary"]["metrics"] if card["key"] == f"{domain}_record_count")
    detail = turn("drilldown_patch", patch=records["drilldown_patch"])
    assert detail["pagination"] == {"page": 1, "page_size": 1, "total": 3, "has_more": True}
    assert detail["items"][0]["item_kind"] == "achievement_record"
    assert detail["applied_query"] == {**summary["applied_query"], "operation": "list", "page": 1}
    assert turn("drilldown_patch", patch={"page": 2})["items"] == summary["items"]
    assert agent.teacher.get(ROOT + "/runs/" + first["query_run_id"]).json()["items"] == first["items"]


def test_explicit_date_range_and_grade_are_preserved():
    spec = {"domain": "paper", "filters": [{"field": "grade", "value": "2026级"}]}
    spec["time_range"] = {"from": "2026-01-01", "to": "2026-10-20", "field": "status_date"}
    _, result = parse_tool("query_papers", {"spec": spec})
    assert result.time_range.date_to == "2026-10-20"
    assert result.filters[0].value == "2026级"
