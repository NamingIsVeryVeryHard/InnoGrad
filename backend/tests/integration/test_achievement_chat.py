"""Exercise achievement queries through the same conversations and replay API as papers."""

from datetime import date

import pytest

from app.teacher_agent.planner import PlanRequest, _validate
from test_dsh_achievement_queries import archive, fixture_form, submit_record
from test_teacher_agent_conversations import CONVERSATIONS, ROOT, question
from test_workflow import post


@pytest.mark.parametrize("domain,path,proof,message,date_field", [
    ("software_copyright", "software-project-submissions/valid-software-registered.json",
     "copyright_certificate", "查询2026年所有已登记的软著", "registration_date"),
    ("research_project", "software-project-submissions/valid-research-project-minimal.json",
     None, "查询2026年科研项目", "completion_date"),
    ("competition", "competition-and-exchange/competition-valid.json",
     None, "列出2026年竞赛获奖情况", "award_date"),
    ("exchange", "competition-and-exchange/exchange-modes.json",
     "presentation_proof", "查询2026年学术交流", "activity_date"),
])
def test_achievement_chat(app_env, domain, path, proof, message, date_field):
    _, clients, _ = app_env
    teacher = clients["teacher"]
    sid, version = submit_record(app_env, domain, fixture_form(domain, path), proof)
    url = CONVERSATIONS + "/" + post(teacher, CONVERSATIONS, {}).json()["id"]

    def ask(text, index):
        response = post(teacher, url + "/turns", question(text, index))
        assert response.status_code == 200, response.text
        return response.json()["result"]

    assert ask(message, 0)["pagination"]["total"] == 0
    archive(app_env, sid, version)
    result = ask(message, 1)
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
    assert ask("只看硕士生", 2)["pagination"]["total"] == 0
    assert teacher.get(url).json()["active_query"]["domain"] == domain
    replay = ROOT + "/runs/" + result["query_run_id"]
    assert teacher.get(replay).json()["items"] == result["items"]
    assert clients["manager"].get(replay).status_code == 404
    assert ask("查看2026年论文", 3)["applied_query"]["domain"] == "paper"


def test_year_and_grade():
    request = PlanRequest("查询2026年已录用论文", None, date(2026, 10, 20))
    spec = {"domain": "paper", "filters": [{"field": "year", "value": "2026级"}]}
    with pytest.raises(ValueError, match="cohort"):
        _validate({"action": "replace", "spec": spec}, request)
    spec["time_range"] = {"from": "2026-01-01", "to": "2026-10-20", "field": "status_date"}
    request = PlanRequest("查询2026级学生2026年论文", None, request.today)
    result = _validate({"action": "replace", "spec": spec}, request)
    assert result.spec.time_range.date_to == "2026-12-31"
    assert result.spec.filters[0].value == "2026级"
