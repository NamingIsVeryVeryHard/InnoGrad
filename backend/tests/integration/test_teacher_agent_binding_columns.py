"""Pi receipts and A2UI must share the persisted result's column names."""

import json

from test_assessments import make_task, scholarship, submit
from test_dsh_achievement_queries import fixture_form, submit_record
import test_teacher_agent_publication_status as papers
import test_teacher_agent_tools as tools
from test_teacher_agent_tools import tool_result

agent, clock, env = tools.agent, tools.clock, tools.env
mixed_papers = papers.mixed_papers


def test_turn_receipt_columns_bind_across_domains(agent, env, mixed_papers):
    task = make_task(env, "scholarship")
    submit(env, task, "scholarship", form=scholarship(title="合成奖项"))
    form = fixture_form("competition", "competition-and-exchange/competition-valid.json")
    submit_record(env, "competition", form, None)

    def analyze(token):
        summary = tool_result(agent.query(token, name="summarize_papers", group_by="grade"))
        assert summary["bindings"]["dimensions"] == ["year"]
        group = summary["breakdown"][0]
        assert group["group_key"]["year"] == group["drilldown"]["arguments"]["grade"]
        nodes = [{"component": "BarChart", "run": summary["run"], "dimension": "year"}]
        for name, fields in [
            ("list_papers", ["title", "year"]),
            ("list_scholarships", ["application_status", "campaign_year", "year"]),
            ("list_competitions", ["competition_name", "award_level", "award_date"]),
        ]:
            filters = {"review_status": "pending_review"} if name == "list_competitions" else {}
            view = tool_result(agent.query(token, name=name, **filters))
            columns = set(view["bindings"]["fields"])
            assert set(fields) <= columns
            assert not columns.intersection({"item_kind", "date_field", "version_number", "simulation", "publicity_url"})
            assert view["items"] and all(columns <= row.keys() for row in view["items"])
            nodes.append({"component": "DataTable", "run": view["run"], "fields": fields})
        tasks = tool_result(agent.query(token, name="summarize_scholarships", group_by="task"))
        assert tasks["breakdown"][0]["group_key"] == {"task_id": task}
        assert tasks["bindings"]["dimensions"] == []
        return json.dumps({"surfaces": nodes})

    response = agent.ask(analyze, message="按年级统计论文，列出论文、奖学金和竞赛明细")
    assert response.status_code == 200
    assert response.json()["results"][3]["items"][0]["fields"]["award_level"] == form["award_level"]
