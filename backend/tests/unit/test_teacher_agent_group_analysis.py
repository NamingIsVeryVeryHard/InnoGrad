import json
from typing import TypedDict, cast

import pytest

from app.teacher_agent.contract import FactBlock, LayoutNode, UIBlock, BreakdownRow, METRIC_CATALOG, MetricCard, PaperQuerySpec, ResultEnvelope
from app.teacher_agent.answer import parse_answer, preview_surface, preview_text, validate_bindings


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


def test_preview_streams_numbers_before_and_after_query():
    partial = '{"blocks":[{"type":"Text","text":"共 12'
    for results in ([], [paper_result("a", 12, 3)]):
        assert preview_text(partial, results) == "共 12"
        assert preview_text(partial + " 篇，涉及三人。", results) == "共 12 篇，涉及三人。"


def test_json_repair_gets_location_without_repeating_model_text():
    with pytest.raises(ValueError) as caught:
        parse_answer('{"blocks":[\nprivate-marker]}', [])
    assert "第 2 行第 1 列" in str(caught.value)
    assert "private-marker" not in str(caught.value)
    with pytest.raises(ValueError, match="同一个 blocks"):
        parse_answer('{"blocks":[]} ,{"type":"Text","text":"test"}', [])


def test_mixed_group_and_summary_fact_feedback():
    result = paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])
    fact = {**FACT, "group_key": {"degree": "博士"}}
    with pytest.raises(ValueError, match="汇总指标不要传 group_key"):
        parse_answer(json.dumps({"blocks": [fact]}), [result])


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


class PreviewBinding(TypedDict):
    metrics: list[object]
    breakdown: list[dict[str, object]]


class PreviewNode(TypedDict):
    children: list[object]


class PreviewBlock(TypedDict, total=False):
    text: str
    node: PreviewNode


def test_ui_inside_answer_preserves_order_bindings_and_limits() -> None:
    result = paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])
    ui = {"type": "UI", "node": {"component": "BarChart", "run": "r1"}}
    blocks = [{"type": "Text", "text": "按学位分组。"}, ui, FACT, {"type": "Text", "text": "条。"}]
    raw = json.dumps({"blocks": blocks}, ensure_ascii=False)
    answer = parse_answer(raw, [result])
    assert [block.type for block in answer.blocks] == ["Text", "UI", "Fact", "Text"]
    assert preview_text(raw, [result]) == "按学位分组。"
    with pytest.raises(ValueError):
        parse_answer(raw, [])
    with pytest.raises(ValueError):
        parse_answer(json.dumps({"blocks": [ui] * 8, "surfaces": [ui["node"]]}), [result])


def test_stream_nested_dashboard_exposes_only_bound_display_values():
    results = [paper_result("private-id", 3, 2, group_counts=[("博士", 3, 2)]),
               paper_result("unrelated", 96, 9)]
    chart = {"component": "DonutChart", "run": "r1"}
    node = {"component": "Tabs", "children": [{"component": "Section", "text": "概览 }",
            "children": [chart, {"component": "DataTable", "run": "r1", "fields": ["degree"]}]}]}
    wire = json.dumps({"blocks": [{"type": "UI", "node": node}, {"type": "Text", "text": "统计结束"}]},
                      ensure_ascii=False)
    assert preview_surface(wire.split('"r1"')[0] + '"r1"', results) is None
    early = preview_surface(wire.split('"DataTable"')[0], results)
    assert early is not None
    bindings = cast(list[PreviewBinding | None], early["bindings"])
    assert bindings[1] is None and bindings[0] is not None and bindings[0]["metrics"] == []
    assert bindings[0]["breakdown"][0]["record_count"] == 3
    assert "private-id" not in str(early) and "drilldown_patch" not in str(early)
    late = preview_surface(wire.split("结束")[0], results)
    assert late is not None
    answer = cast(dict[str, list[dict[str, object]]], late["answer"])
    assert answer["blocks"][-1]["text"] == "统计"
    assert "DataTable" in str(late["messages"]) and "DataTable" not in str(early["messages"])
    assert preview_surface(wire.replace("r1", "r3"), results) is None
    payload = json.dumps({"blocks": [{"type": "UI", "node": node}]})
    extra = payload[:-3] + "]" + payload[-3:]
    assert parse_answer(extra, results) == parse_answer(payload, results)
    with pytest.raises(ValueError):
        parse_answer(payload + " unrelated", results)


def test_flat_components_stream_in_agent_order_and_bind_to_their_own_run():
    results = [paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])]
    blocks = [{"type": "Text", "text": "分析"},
              {"component": "Tabs", "id": "panel"},
              {"component": "Section", "id": "overview", "parent": "panel", "text": "图"},
              {"component": "BarChart", "run": "r1", "parent": "overview"},
              {"component": "Section", "id": "details", "parent": "panel", "text": "表"},
              {"component": "DataTable", "run": "r1", "fields": ["degree"], "parent": "details"}]
    wire = json.dumps({"blocks": blocks})
    early = preview_surface(wire.split('"DataTable"')[0], results)
    assert early is not None
    preview = cast(dict[str, list[PreviewBlock]], early["answer"])
    panel = preview["blocks"][1]
    assert "node" in panel and len(panel["node"]["children"]) == 1
    answer = parse_answer(wire, results)
    block = answer.blocks[1]
    assert isinstance(block, UIBlock) and isinstance(block.node, LayoutNode)
    chart, table = block.node.children
    assert isinstance(chart, LayoutNode) and isinstance(table, LayoutNode)
    assert [chart.text, table.text] == ["图", "表"]
    assert parse_answer(wire.replace('"component":', '"type":'), results) == answer
    with pytest.raises(ValueError):
        parse_answer(wire.replace('"parent": "details"', '"parent": "missing"'), results)


def test_nested_layout_accepts_flat_children_and_rejects_unauthorized_bindings() -> None:
    results = [paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])]
    blocks: list[dict[str, object]] = [{"type": "Tabs", "id": "root", "children": [
        {"component": "Section", "id": "first", "parent": "root", "text": "图表"}]},
        {"type": "DonutChart", "parent": "first", "run": "r1"}]
    panel, = parse_answer(json.dumps({"blocks": blocks}), results).blocks
    assert isinstance(panel, UIBlock) and isinstance(panel.node, LayoutNode)
    section, = panel.node.children
    assert isinstance(section, LayoutNode) and section.text == "图表"
    chart, = section.children
    assert chart.component == "DonutChart"
    blocks.append({"component": "DataTable", "parent": "first", "run": "r2", "fields": ["student_name"]})
    with pytest.raises(ValueError, match="run 只能引用本轮成功查询"):
        parse_answer(json.dumps({"blocks": blocks}), results)


def test_grouped_rows_cannot_substitute_for_summary_metrics():
    result = paper_result("a", 3, 2, group_counts=[("博士", 3, 2)])
    fact = json.dumps({"blocks": [FACT]})
    block = parse_answer(fact, [result]).blocks[0]
    assert isinstance(block, FactBlock) and block.metric == FACT["metric"]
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
