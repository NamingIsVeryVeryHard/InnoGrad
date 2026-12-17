import json
from pathlib import Path

import pytest

from app.teacher_agent.answer import history_answer, parse_answer, validate_bindings
from app.teacher_agent.contract import (
    BreakdownRow, PaperQuerySpec, PlannerInvalidOutputError, ResourceNotFoundError,
    ResultEnvelope, RetryableToolInputError, ScholarshipQuerySpec, TeacherAgentError,
)
from app.teacher_agent.privacy import (
    agent_tool_view, has_free_text, planner_view, prepare_question,
    resolve_agent_spec, student_ids,
)

from app.teacher_agent.queries import Student


ROSTER = [Student("id-a", "李四", "A100"), Student("id-b", "王宁", "B200")]
FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "teacher-agent" / "schemas_and_mocks.json"


@pytest.fixture
def portrait():
    return ResultEnvelope.model_validate(json.loads(FIXTURES.read_text())["mocks"]["student_portrait_trace"])


def test_scholarship_context_removes_free_text_and_keeps_explicit_null(portrait):
    spec = ScholarshipQuerySpec(source="applications", application_filters={
        "title": "学生姓名", "grade": "自定义年级", "degree": None,
    })
    assert has_free_text(spec)
    view = planner_view(spec)
    assert view.model_dump()["application_filters"] == {"degree": None}
    assert not has_free_text(view)
    scope = agent_tool_view(portrait.model_copy(update={"applied_query": spec}))["applied_query"]
    assert scope["application_filters"] == {"degree": None}
    assert set(scope["application_filter_fields"]) == {"title", "grade", "degree"}
    assert "学生姓名" not in str(scope) and "自定义年级" not in str(scope)


def test_scholarship_context_preserves_only_typed_years():
    spec = ScholarshipQuerySpec(source="applications", application_filters={
        "period": "2026-2027", "grade": "2023级", "title": "个人信息",
    })
    view = planner_view(spec)
    assert view.model_dump()["application_filters"] == {"period": "2026-2027", "grade": "2023级"}
    assert not has_free_text(view)
    private = ScholarshipQuerySpec(source="applications", application_filters={"period": "学生姓名", "grade": None})
    assert planner_view(private).model_dump()["application_filters"] == {"grade": None}


def test_prepare_question_preserves_prose_and_redacts_roster_names():
    question = "李四：你觉得投稿前后的研究节奏有什么变化？\n请结合导师反馈。"
    assert prepare_question(question, ROSTER) == (question.replace("李四", "指定学生"), ["id-a"])
    assert prepare_question("查看李四的论文", ROSTER) == ("查看指定学生的论文", ["id-a"])
    assert prepare_question(" \t", ROSTER) == (None, [])


def test_same_name_selectors_can_be_disambiguated_by_number_or_id():
    students = [*ROSTER, Student("id-c", "李四", "C300")]
    name = {"field": "student_name", "value": "李四"}
    spec = PaperQuerySpec(filters=[name])
    assert student_ids(resolve_agent_spec(spec, [], students)) == ["id-a", "id-c"]
    for field, value in (("student_number", "C300"), ("student_id", "id-c")):
        spec = PaperQuerySpec(filters=[name, {"field": field, "value": value}])
        assert student_ids(resolve_agent_spec(spec, [], students)) == ["id-c"]


@pytest.mark.parametrize(("field", "value"), [
    ("student_id", "id-a"), ("student_name", "李四"), ("student_number", "A100"),
    ("student_id", "selected-student"),
])
def test_authorized_selectors_preserve_query_filters(field, value):
    spec = PaperQuerySpec(filters=[{"field": field, "value": value}, {"field": "major", "value": "物理"}])
    resolved = resolve_agent_spec(spec, ["id-a"], ROSTER)
    assert student_ids(resolved) == ["id-a"]
    assert resolved.filters[0].value == "物理"


def test_named_student_and_group_can_be_compared_in_one_turn():
    selected = ["id-a"]
    group = PaperQuerySpec(filters=[{"field": "degree", "value": "博士"}])
    assert resolve_agent_spec(group, selected, ROSTER) == group
    for field, value in (("student_id", "id-b"), ("student_name", ROSTER[1].name), ("student_number", "B200")):
        spec = PaperQuerySpec(filters=[{"field": field, "value": value}])
        assert student_ids(resolve_agent_spec(spec, selected, ROSTER)) == ["id-b"]
    combined = PaperQuerySpec(filters=[{"field": "student_id", "operator": "in",
                                        "value": ["selected-student", "id-b"]}])
    assert student_ids(resolve_agent_spec(combined, selected, ROSTER)) == ["id-a", "id-b"]


@pytest.mark.parametrize(("field", "value", "selected"), [
    ("student_id", "hidden", []),
    ("student_id", "hidden", ["id-a"]), ("student_number", "hidden", ["id-a"]),
    ("student_id", "selected-student", ["revoked"]),
])
def test_scope_is_checked_before_execution(field, value, selected):
    with pytest.raises(ResourceNotFoundError):
        resolve_agent_spec(PaperQuerySpec(filters=[{"field": field, "value": value}]), selected, ROSTER)


def test_unknown_names_have_identical_neutral_feedback():
    messages = []
    for name in ("校外学生", "未登记姓名"):
        spec = PaperQuerySpec(filters=[{"field": "student_name", "operator": "eq", "value": name}])
        with pytest.raises(RetryableToolInputError) as caught:
            resolve_agent_spec(spec, [], ROSTER)
        messages.append(str(caught.value))
        assert name not in messages[-1]
    assert messages[0] == messages[1]


@pytest.mark.parametrize("field", ["student_id", "student_number"])
def test_unknown_name_cannot_mask_a_denied_identifier(field):
    spec = PaperQuerySpec(filters=[
        {"field": "student_name", "value": "校外学生"}, {"field": field, "value": "hidden"},
    ])
    with pytest.raises(ResourceNotFoundError):
        resolve_agent_spec(spec, [], ROSTER)


def test_sentinel_cannot_discard_other_subject_selectors():
    spec = PaperQuerySpec(filters=[{"field": "student_id", "value": "selected-student"},
                                   {"field": "student_name", "value": ROSTER[1].name}])
    with pytest.raises(ResourceNotFoundError):
        resolve_agent_spec(spec, ["id-a"], ROSTER)
    with pytest.raises(PlannerInvalidOutputError):
        resolve_agent_spec(spec, [], ROSTER)


def test_view_is_stable_between_preview_and_materialized_turn(portrait):
    view = agent_tool_view(portrait)
    assert set(view) == {"query_run_id", "applied_query", "metrics", "breakdown", "items", "portrait", "pagination"}
    assert view["portrait"]["student_id"] == portrait.portrait.student_id
    assert view["items"][0]["student_name"] == portrait.items[0].student_name
    assert view["metrics"] == {card.key: card.value for card in portrait.summary.metrics}
    stored = portrait.model_copy(update={
        "conversation_id": "conversation", "turn_id": "turn",
        "summary": portrait.summary.model_copy(update={"data_as_of": "later", "scope_recomputed": True}),
    })
    assert agent_tool_view(stored) == view
    changed = stored.model_copy(update={"portrait": portrait.portrait.model_copy(update={"major": "新专业"})})
    assert agent_tool_view(changed) != view


def test_receipt_shows_applied_fields_without_private_values(portrait):
    spec = PaperQuerySpec(filters=[
        {"field": "student_id", "value": "private-id"}, {"field": "major", "value": "private-major"},
        {"field": "year", "value": "private-grade"}, {"field": "degree", "value": "博士"},
    ])
    scope = agent_tool_view(portrait.model_copy(update={"applied_query": spec}))["applied_query"]
    assert scope["basis"] == "current_effective_archives"
    assert scope["time_range"] is None
    assert scope["filters"] == [
        {"field": "student_id", "operator": "eq", "value": "selected-student"},
        {"field": "major", "operator": "eq"}, {"field": "grade", "operator": "eq"},
        {"field": "degree", "operator": "eq", "value": "博士"},
    ]
    assert "private-" not in str(scope)


def test_aggregate_view_suppresses_detail_and_ui_metadata(portrait):
    row = BreakdownRow(group_key={"publication_status": "submitted"}, label="已投稿", record_count=3, student_count=2)
    aggregate = portrait.model_copy(update={"applied_query": PaperQuerySpec(),
                                            "summary": portrait.summary.model_copy(update={"breakdown": [row]})})
    view = agent_tool_view(aggregate)
    assert view["items"] == [] and view["portrait"] is None
    assert view["breakdown"] == [{"group_key": row.group_key, "record_count": 3, "student_count": 2}]
    with pytest.raises(TeacherAgentError):
        agent_tool_view(ResultEnvelope(status="clarification_needed", clarification={"message": "请选择学生"}))


def test_history_rebinds_only_facts_and_data_nodes(portrait):
    literal = "仅即时回答可见的 2026 年解读"
    fact = {"type": "Fact", "run": "r1", "metric": "paper_record_count"}
    nodes = [
        {"component": "Portrait", "run": "r1"},
        {"component": "Evidence", "run": "r1"},
        {"component": "Drilldown", "run": "r1", "metric": "paper_record_count"},
        {"component": "DataTable", "run": "r1", "fields": ["student_name", "title"]},
    ]
    answer = parse_answer(json.dumps({
        "blocks": [{"type": kind, "text": literal, "runs": ["r1"]} for kind in ("Text", "Inference")] + [fact],
        "surfaces": [{"component": "Section", "text": literal, "children": [
            {"component": "Accordion", "text": literal, "children": [
                {"component": kind, "text": literal} for kind in ("Heading", "Text", "Followup")
            ]}, *nodes,
        ]}],
    }), [portrait])
    assert answer.blocks[0].text == answer.blocks[1].text == literal
    saved = history_answer(answer)
    assert saved == {"kind": "answer", "blocks": [fact], "surfaces": [{"component": "Section", "children": nodes}]}
    replay = parse_answer(json.dumps(saved), [portrait])
    assert history_answer(replay) == saved
    for missing in [{"portrait": None}, {"sources": []}, {"items": []}]:
        with pytest.raises(ValueError):
            validate_bindings(replay, [portrait.model_copy(update=missing)])


@pytest.mark.parametrize("field", [
    "authors", "links", "source_ids", "student.name", "not_a_field", "student_id", "submission_id",
    "version_id", "archive_id", "external_article_key", "article_url",
])
def test_table_cannot_fetch_nested_or_unknown_values(portrait, field):
    with pytest.raises(ValueError):
        parse_answer(json.dumps({"surfaces": [{"component": "DataTable", "run": "r1", "fields": [field]}]}), [portrait])


@pytest.mark.parametrize("kind", ["answer", "clarification", "unsupported"])
def test_text_is_ephemeral_and_does_not_undergo_semantic_rewriting(kind):
    text = "2026 年 12 条记录？[r9]\\n需要核实。"
    answer = parse_answer(json.dumps({"kind": kind, "blocks": [{"type": "Text", "text": text}]}), [])
    assert answer.blocks[0].text == text
    assert history_answer(answer) is None


@pytest.mark.parametrize("payload", [
    '{"private-marker":true}', '{"kind":"private-marker"}', '{"blocks":[{"type":"private-marker"}]}',
    json.dumps({"blocks": [{"type": "Text", "text": "private-marker\x00"}]}),
    '{"blocks":[{"type":"Text","text":"private-marker","runs":["r9"]}]}',
    '{"kind":"answer","kind":"answer","blocks":[{"type":"Text","text":"private-marker"}]}',
    '{"surfaces":[{"component":"Metric","run":"r1","metric":"private-marker"}]}',
])
def test_error_feedback_does_not_echo_untrusted_text(payload):
    with pytest.raises(ValueError) as caught:
        parse_answer(payload, [])
    assert "private-marker" not in str(caught.value)


def test_repair_feedback_locates_nested_errors_without_echoing_extra_keys():
    node = {"component": "Metric", "metric": "paper_record_count", "run": "r1", "private-marker": 99}
    payload = {"surfaces": [{"component": "Grid", "children": [node]}]}
    with pytest.raises(ValueError) as caught:
        parse_answer(json.dumps(payload), [])
    message = str(caught.value)
    assert "answer.surfaces[0](Grid).children[0](Metric).<unknown>" in message
    assert "extra_forbidden" in message and "component, run, metric" in message
    assert "private-marker" not in message and "99" not in message


def test_repair_feedback_names_known_fields_and_list_index():
    payload = {"blocks": [{"type": "Text", "text": "test", "runs": ["r1", "private-marker"]}]}
    with pytest.raises(ValueError) as caught:
        parse_answer(json.dumps(payload), [])
    assert "answer.blocks[0](Text).runs[1]" in str(caught.value)
    assert "private-marker" not in str(caught.value)
