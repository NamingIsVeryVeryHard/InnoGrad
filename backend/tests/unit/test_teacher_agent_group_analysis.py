import json

import pytest

from app.teacher_agent.contract import BreakdownRow, METRIC_CATALOG, MetricCard, PaperQuerySpec, ResultEnvelope
from app.teacher_agent.answer import history_answer, parse_answer, preview_text, validate_bindings


@pytest.mark.parametrize("wire", [
    '外部文本',
    '{"reasoning":"不公开"}',
    '{"surfaces":[{"component":"Text","text":"界面说明"}]}',
    '{"blocks":[{"type":"Inference","text":"推断"}]}',
    '{"blocks":[{"type":"Text","runs":["r9"],"text":"错误引用"}]}',
    '{"blocks":[{"type":"Text","text":"非法字段","secret":"x"}]}',
    '{"blocks":[{"type":"Fact","run":"r1","metric":"paper_record_count"},{"type":"Text","text":"条"}]}',
])
def test_stream_rejects_unbound_or_non_prose_content(wire):
    assert preview_text(wire, []) == ""


def paper_result(run_id, count, student_count, *, group_counts=None, metric="paper_published_record_count"):
    grouped = group_counts is not None
    definition = METRIC_CATALOG[metric]
    return ResultEnvelope(
        query_run_id=run_id,
        applied_query=PaperQuerySpec(
            operation="aggregate" if grouped else "list",
            group_by=["degree"] if grouped else [],
            filters=[{"field": "publication_status", "value": "published"}],
        ),
        summary={
            "headline": f"当前有效归档中有 {count} 条符合条件的论文申报记录，涉及 {student_count} 名学生。",
            "metrics": [MetricCard(key=metric, label=definition.label, value=count,
                                   unit=definition.unit, subject=definition.subject)],
            "breakdown": [
                BreakdownRow(group_key={"degree": degree}, label=degree, record_count=papers, student_count=students)
                for degree, papers, students in group_counts or ()
            ],
            "data_as_of": "2026-11-20",
            "basis": "current_effective_archives",
            "scope_student_count": 4,
            "notice": "",
        },
        pagination={"page": 1, "page_size": 50, "total": count, "has_more": False},
    )


FACT = {"type": "Fact", "run": "r1", "metric": "paper_published_record_count"}


@pytest.mark.parametrize("operation", ["difference", "ratio"])
def test_comparisons_bind_the_same_metric_in_both_results(operation):
    results = [paper_result("a", 6, 3), paper_result("b", 2, 1)]
    comparison = {**FACT, "operation": operation, "compare_run": "r2"}
    answer = parse_answer(json.dumps({"blocks": [comparison]}), results)
    assert answer.blocks[0].model_dump() == comparison
    with pytest.raises(ValueError):
        validate_bindings(answer, results[:1])
    with pytest.raises(ValueError):
        validate_bindings(answer, [results[0], paper_result("b", 2, 1, metric="paper_record_count")])


@pytest.mark.parametrize("extra", [
    {"operation": "difference"}, {"compare_run": "r2"}, {"compare_run": "r2", "operation": "ratio"},
    {"value": 6}, {"label": "自定名称"}, {"unit": "篇"}, {"metric": "paper_student_count"},
    {"run": "a"}, {"run": "r0"}, {"run": "r01"}, {"run": "r3"},
])
def test_invalid_fact_or_zero_denominator_is_rejected(extra):
    with pytest.raises(ValueError):
        parse_answer(json.dumps({"blocks": [{**FACT, **extra}]}), [paper_result("a", 6, 3), paper_result("b", 0, 0)])


def test_zero_is_valid_for_a_difference_and_as_a_numerator():
    results = [paper_result("a", 0, 0), paper_result("b", 2, 1)]
    answer = parse_answer(json.dumps({"blocks": [
        {**FACT, "operation": "difference", "run": "r2", "compare_run": "r1"},
        {**FACT, "operation": "ratio", "compare_run": "r2"},
    ]}), results)
    assert len(answer.blocks) == 2


def test_ui_inside_answer_preserves_order_bindings_and_limits():
    result = paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])
    ui = {"type": "UI", "node": {"component": "BarChart", "run": "r1"}}
    blocks = [{"type": "Text", "text": "按学位分组。"}, ui, FACT, {"type": "Text", "text": "条。"}]
    raw = json.dumps({"blocks": blocks}, ensure_ascii=False)
    answer = parse_answer(raw, [result])
    assert [block.type for block in answer.blocks] == ["Text", "UI", "Fact", "Text"]
    assert preview_text(raw, [result]) == "按学位分组。"
    assert [block["type"] for block in history_answer(answer)["blocks"]] == ["UI", "Fact"]
    with pytest.raises(ValueError):
        parse_answer(raw, [])
    with pytest.raises(ValueError):
        parse_answer(json.dumps({"blocks": [ui] * 8, "surfaces": [ui["node"]]}), [result])


def test_grouped_rows_cannot_substitute_for_summary_metrics():
    result = paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])
    fact = json.dumps({"blocks": [FACT]})
    assert parse_answer(fact, [result]).blocks[0].metric == FACT["metric"]
    result.summary.metrics[0] = result.summary.metrics[0].model_copy(update={"group_key": {"degree": "博士"}})
    with pytest.raises(ValueError):
        parse_answer(fact, [result])


@pytest.mark.parametrize("component", ["BarChart", "LineChart", "DonutChart"])
def test_chart_uses_actual_breakdown_and_measure(component):
    grouped = paper_result("a", 5, 4, group_counts=[("博士", 3, 2), ("硕士", 2, 2)])
    chart = {"component": component, "run": "r1", "dimension": "degree", "measure": "student_count"}
    answer = parse_answer(json.dumps({"surfaces": [chart]}), [grouped])
    assert answer.surfaces[0].model_dump() == chart
    with pytest.raises(ValueError):
        validate_bindings(answer, [paper_result("b", 5, 4)])
    for extra in [{"dimension": "publication_status"}, {"measure": "sum"}, {"values": [1, 2]}]:
        with pytest.raises(ValueError):
            parse_answer(json.dumps({"surfaces": [{**chart, **extra}]}), [grouped])


def test_group_table_requires_columns_from_one_source():
    result = paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])
    table = {"component": "DataTable", "run": "r1", "fields": ["degree", "student_count", "record_count"]}
    assert parse_answer(json.dumps({"surfaces": [table]}), [result]).surfaces[0].fields == table["fields"]
    for fields in [[], ["degree", "title"], ["degree", "degree"], ["group_key"], ["label"], ["tasks"]]:
        with pytest.raises(ValueError):
            parse_answer(json.dumps({"surfaces": [{**table, "fields": fields}]}), [result])
