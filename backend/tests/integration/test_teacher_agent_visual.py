import json
from datetime import date
from pathlib import Path

import pytest
from httpx import Response

from app.seed_scenarios import seed_scenarios
from app.teacher_agent.contract import METRIC_CATALOG, MetricCard, PaperQuerySpec, ResultEnvelope
from app.teacher_agent.answer import parse_answer
from test_teacher_agent_conversations import CONVERSATIONS
import test_teacher_agent_tools as tools
from test_teacher_agent_tools import tool_result
from test_workflow import post


agent, clock, env = tools.agent, tools.clock, tools.env


def _ok_result(run_id="run-1"):
    definition = METRIC_CATALOG["paper_record_count"]
    return ResultEnvelope(
        query_run_id=run_id,
        applied_query=PaperQuerySpec(operation="aggregate", group_by=["publication_status"]),
        summary={
            "headline": "当前有效归档中有 5 条符合条件的论文申报记录，涉及 2 名学生。",
            "metrics": [
                MetricCard(
                    key=definition.key,
                    label=definition.label,
                    value=5,
                    unit=definition.unit,
                    subject=definition.subject,
                )
            ],
            "breakdown": [],
            "data_as_of": "2026-11-22",
            "basis": "current_effective_archives",
            "scope_student_count": 2,
            "notice": "",
        },
        pagination={"page": 1, "page_size": 50, "total": 5, "has_more": False},
    )


def test_group_facts_require_an_exact_authorized_key() -> None:
    result = _ok_result().model_dump()
    key = {"degree": "博士", "publication_status": "published"}
    result["summary"]["breakdown"] = [
        {"group_key": key, "label": "博士已发表", "record_count": 3, "student_count": 1}
    ]
    result = ResultEnvelope.model_validate(result)
    fact = {"type": "Fact", "run": "r1", "metric": "record_count", "group_key": key}
    answer = parse_answer(json.dumps({"blocks": [fact]}), [result])
    assert answer.blocks[0].group_key == key
    for bad in ({"group_key": {"degree": "博士"}}, {"group_key": None}, {"metric": "paper_record_count"},
                {"value": 9}, {"compare_run": "r1", "operation": "ratio"}):
        with pytest.raises(ValueError):
            parse_answer(json.dumps({"blocks": [fact | bad]}), [result])


METRIC = {"component": "Metric", "run": "r1", "metric": "paper_record_count"}


@pytest.mark.parametrize("invalid", [
    {**METRIC, "run": "another-turn"}, {**METRIC, "component": "Html"},
    {**METRIC, "url": "https://invalid.example"}, {**METRIC, "action": {"page": 2}},
    {**METRIC, "value": 999}, {**METRIC, "run_id": "run-1"},
    {"component": "DataTable", "run": "r1", "fields": ["title"], "items": [{"title": "伪造"}]},
    {"component": "Drilldown", "run": "r1"}, {**METRIC, "component": "Drilldown"},
    {"component": "BarChart", "run": "r1"}, {"component": "Portrait", "run": "r1"},
    {"component": "Evidence", "run": "r1"}, {"component": "Column", "children": []}, None,
])
def test_rejects_untrusted_or_unavailable_nodes_even_when_nested(invalid):
    with pytest.raises(ValueError):
        parse_answer(json.dumps({"surfaces": [{"component": "Row", "children": [METRIC, invalid]}]}), [_ok_result()])


def test_layout_requires_verified_current_results_and_is_bounded():
    raw = json.dumps({"surfaces": [METRIC]})
    for results in [[], [ResultEnvelope(status="clarification_needed", clarification={"message": "请补充条件"})]]:
        with pytest.raises(ValueError):
            parse_answer(raw, results)
    deep = METRIC
    for _ in range(8):
        deep = {"component": "Column", "children": [deep]}
    for surfaces in [[deep], [METRIC] * 9, [{"component": "Row", "children": [METRIC] * 64}]]:
        with pytest.raises(ValueError):
            parse_answer(json.dumps({"surfaces": surfaces}), [_ok_result()])


@pytest.mark.parametrize("payload", [
    {}, {"blocks": [{"type": "Text", "text": " "}]}, {"analysis": "旧回答", "views": []},
    {"kind": "clarification", "surfaces": [METRIC]},
    {"kind": "unsupported", "blocks": [{"type": "Inference", "text": "待核实"}]},
    {"blocks": [{"type": "Text", "text": "a" * 4000}] * 4},
    {"blocks": [{"type": "Text", "text": "a"}] * 65},
])
def test_invalid_answer_is_rejected_without_an_automatic_layout(payload):
    with pytest.raises(ValueError):
        parse_answer(json.dumps(payload), [_ok_result()])


def test_invalid_json_keeps_grouped_results_without_a_default_chart(agent, tmp_path):
    seed_scenarios(agent.sessions, tmp_path / "files", tmp_path / "bundle", date(2026, 11, 19))

    def analyze(token):
        tool_result(agent.query(token, name="summarize_papers", group_by="publication_status"))
        return '{"blocks":'

    response = agent.ask(analyze).json()
    assert response["result"]["summary"]["breakdown"]
    assert response["turn"]["answer"] is None
    assert response["turn"]["answer_error"]


def test_query_accepts_free_text_and_repeated_metric_without_revision(agent: tools.Agent) -> None:
    text = "共 0 条，涉及零人。占比为"
    blocks = [
        {"type": "Fact", "run": "r1", "metric": "paper_record_count"},
        {"type": "UI", "node": METRIC},
        {"type": "Text", "text": text},
    ]

    def analyze(token: str) -> str:
        tool_result(agent.query(token, name="summarize_papers"))
        return json.dumps({"blocks": blocks})

    turn = agent.ask(analyze).json()["turn"]
    assert agent.revisions == []
    assert turn["answer_error"] is None
    fact, card, prose = turn["answer"]["blocks"]
    assert fact["metric"] == card["node"]["metric"] == "paper_record_count"
    assert prose["text"] == text


def test_portrait_remains_visible_even_when_model_requests_unavailable_table(agent):
    def analyze(token):
        view = tool_result(agent.query(token, name="get_student_portrait", student_id=agent.ids["student1"]))
        return json.dumps({"surfaces": [{"component": "DataTable", "run": view["run"], "fields": ["unknown"]}]})

    response = agent.ask(analyze).json()
    assert response["result"]["portrait"]["student_id"] == agent.ids["student1"]
    assert response["turn"]["answer"] is None and response["turn"]["answer_error"]


def test_multiple_views_bind_in_order_to_current_results(agent: tools.Agent) -> None:
    def analyze(token: str) -> str:
        papers = tool_result(agent.query(token, name="summarize_papers"))
        applications = tool_result(agent.query(token, name="summarize_scholarships"))
        return json.dumps({"surfaces": [
            {"run": view["run"], "component": "Metric", "metric": next(iter(view["metrics"]))}
            for view in [applications, papers]
        ]})

    reply = agent.ask(analyze)
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["turn"]["answer_error"] is None
    assert [v["run"] for v in body["turn"]["answer"]["surfaces"]] == ["r2", "r1"]
    assert body["turn"]["run_ids"] == [result["query_run_id"] for result in body["results"]]


def test_clarification_has_no_fabricated_results(agent):
    question = "请明确申报批次？"
    reply = agent.ask(lambda _: json.dumps({"kind": "clarification", "blocks": [{"type": "Text", "text": question}]}))
    assert reply.status_code == 200, reply.text
    assert reply.json()["result"]["clarification"]["message"] == question
    assert reply.json()["turn"]["answer"]["surfaces"] == []
    assert not reply.json()["turn"]["run_ids"]


def test_annual_visual_and_doctoral_followup_bind_current_runs_and_drill_to_published_records(
    agent: tools.Agent, tmp_path: Path,
) -> None:
    seed_scenarios(agent.sessions, tmp_path / "files", tmp_path / "bundle", date(2026, 11, 19))
    annual_query = {
        "operation": "aggregate", "basis": "current_effective_archives",
        "group_by": ["publication_status"],
        "time_range": {"field": "status_date", "from": "2026-01-01", "to": "2026-12-31"},
    }
    doctoral_filter = {"field": "degree", "operator": "eq", "value": "博士"}

    def answer(view):
        return json.dumps({
            "blocks": [{"type": "Fact", "run": view["run"], "metric": "paper_record_count"}],
            "surfaces": [{"component": "BarChart", "run": view["run"]}],
        })

    annual_response = agent.ask(
        lambda token: answer(tool_result(agent.query(token, spec=annual_query))),
        message="今年科研成果怎么样？",
    )
    assert annual_response.status_code == 200, annual_response.text
    annual = annual_response.json()
    chart = {"component": "BarChart", "run": "r1", "dimension": None, "measure": "record_count"}
    assert annual["turn"]["answer"]["surfaces"] == [chart]
    assert annual["turn"]["run_ids"] == [annual["result"]["query_run_id"]]
    assert annual["turn"]["answer"]["blocks"][0]["metric"] == "paper_record_count"

    doctoral_response = agent.ask(
        lambda token: answer(tool_result(agent.query(token, spec={**annual_query, "filters": [doctoral_filter]}))),
        key="doctoral", version=annual["conversation_lock_version"], message="只看博士生呢？",
    )
    assert doctoral_response.status_code == 200, doctoral_response.text
    doctoral = doctoral_response.json()
    run_id = doctoral["result"]["query_run_id"]
    assert doctoral["turn"]["answer"]["surfaces"] == [chart]
    assert doctoral["turn"]["run_ids"] == [run_id]
    assert run_id not in annual["turn"]["run_ids"]
    assert doctoral["result"]["applied_query"]["filters"] == [doctoral_filter]
    published = next(
        row for row in doctoral["result"]["summary"]["breakdown"] if row["group_key"] == {"publication_status": "published"}
    )
    total = sum(row["record_count"] for row in doctoral["result"]["summary"]["breakdown"])
    fact = doctoral["turn"]["answer"]["blocks"][0]
    assert fact["type"] == "Fact" and fact["run"] == "r1" and fact["metric"] == "paper_record_count"
    assert next(card["value"] for card in doctoral["result"]["summary"]["metrics"] if card["key"] == fact["metric"]) == total
    detail: Response = post(agent.teacher, f"{CONVERSATIONS}/{agent.conversation}/turns", {
        "expected_lock_version": doctoral["conversation_lock_version"],
        "input": {"mode": "drilldown_patch", "parent_run_id": run_id, "patch": published["drilldown_patch"]},
    })
    assert detail.status_code == 200, detail.text
    assert detail.json()["turn"]["answer"] is None
    result = detail.json()["result"]
    assert result["applied_query"]["time_range"] == annual_query["time_range"]
    assert result["applied_query"]["filters"] == [
        doctoral_filter, {"field": "publication_status", "operator": "eq", "value": "published"},
    ]
    assert len(result["items"]) == published["record_count"]
    assert all(item["submission_id"] and item["publication_status"] == "published" for item in result["items"])
    material = agent.teacher.get(f"/api/v1/submissions/{result['items'][0]['submission_id']}")
    assert material.status_code == 200, material.text


def test_monthly_line_and_drilldown(agent: tools.Agent, tmp_path: Path) -> None:
    seed_scenarios(agent.sessions, tmp_path / "files", tmp_path / "bundle", date(2026, 11, 19))

    def analyze(token: str) -> str:
        tool_result(agent.query(token, name="summarize_papers", year=2026, degree="博士", group_by="month"))
        return '<a2ui>\nroot = LineChart("r1", "record_count", "month")\n</a2ui>'

    body = agent.ask(analyze, message="2026年博士生论文按月份画折线图").json()
    assert not body["turn"]["answer_error"]
    result = ResultEnvelope.model_validate(body["result"])
    assert result.summary
    rows = result.summary.breakdown
    assert [row.group_key["month"] for row in rows] == [f"2026-{month:02}" for month in range(1, 13)]
    assert sum(row.record_count for row in rows) == 9
    assert all(row.drilldown_patch is None for row in rows if not row.record_count)
    selected = next(row for row in rows if row.record_count)
    response = agent.teacher.post(
        f"/api/v1/teacher-agent/runs/{result.query_run_id}/drilldown?region=inline",
        json={"group_key": selected.group_key, "measure": "record_count"},
    )
    assert response.status_code == 200
    details = response.json()["result"]["items"]
    assert len(details) == selected.record_count
    assert all(item["status_date"].startswith(selected.group_key["month"]) for item in details)
