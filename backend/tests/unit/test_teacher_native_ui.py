import pytest

from app.teacher_agent.answer import AnswerBindingError
from app.teacher_agent.contract import (
    BreakdownRow,
    MetricCard,
    Pagination,
    PaperQuerySpec,
    ResultEnvelope,
    ResultSummary,
)
from app.teacher_agent.native_ui import TeacherStream, compile_reply


def test_prose_and_ui_stream_in_order_and_replay_the_same_components() -> None:
    parts = [
        "先看",
        "结果。",
        "<a2ui>\nroot = Column([a, b])\n",
        'a = Heading("分布")\n',
        'b = Text("说明")\n</a2ui>',
        "小结。",
    ]
    stream = TeacherStream([])
    for part in parts[:4]:
        stream.feed(part)
    assert stream.messages[-1]["updateComponents"] == {
        "surfaceId": "part-2",
        "components": [{"id": "a", "component": "Heading", "text": "分布"}],
    }
    for part in parts[4:]:
        stream.feed(part)
    messages = stream.finish()
    assert [key for m in messages for key in m if key != "version"] == [
        "createSurface",
        "createSurface",
        "updateComponents",
        "updateComponents",
        "createSurface",
    ]
    replay = compile_reply("".join(parts), [])
    assert replay[0] == messages[0]
    assert replay[-1] == messages[-1]
    assert replay[1]["createSurface"] == {
        "surfaceId": "part-2",
        "catalogId": "https://innograd.local/teacher/catalog.json",
        "components": [
            {"id": "root", "component": "Column", "children": ["a", "b"]},
            {"id": "a", "component": "Heading", "text": "分布"},
            {"id": "b", "component": "Text", "text": "说明"},
        ],
    }


def test_component_cannot_reference_an_unavailable_run() -> None:
    with pytest.raises(ValueError, match="本轮工具回执"):
        compile_reply('<a2ui>\nroot = Metric("r1", "paper_record_count")\n</a2ui>', [])


def test_compare_bars_binds_authorized_summary_metrics_and_preserves_zero() -> None:
    metric = MetricCard(
        key="paper_record_count",
        label="论文申报记录数",
        value=3,
        unit="条",
        subject="paper_record",
    )
    grouped_metric = metric.model_copy(
        update={"value": 2, "group_key": {"degree": "博士"}}
    )
    zero_metric = metric.model_copy(update={"value": 0})
    results = [
        ResultEnvelope(
            query_run_id=f"paper-run-{index}",
            applied_query=PaperQuerySpec(operation="aggregate"),
            summary=ResultSummary(
                headline="论文申报",
                metrics=metrics,
                data_as_of="2026-11-20",
                basis="current_effective_archives",
                scope_student_count=1,
                notice="",
            ),
            pagination=Pagination(page=1, page_size=50, total=0, has_more=False),
        )
        for index, metrics in enumerate(([metric, grouped_metric], [zero_metric]), 1)
    ]
    reply = '<a2ui>\nroot = CompareBars(["r1", "r2"], "paper_record_count", ["甲", "乙"])\n</a2ui>'
    messages = compile_reply(reply, results)
    assert messages[0]["createSurface"] == {
        "surfaceId": "part-1",
        "catalogId": "https://innograd.local/teacher/catalog.json",
        "components": [
            {
                "id": "root",
                "component": "CompareBars",
                "runs": ["r1", "r2"],
                "metric": "paper_record_count",
                "labels": ["甲", "乙"],
            },
        ],
    }
    assert {
        "version": "1.0",
        "updateDataModel": {
            "surfaceId": "part-1",
            "path": "/results",
            "value": {
                "r1": {"metrics": {"paper_record_count": 3}},
                "r2": {"metrics": {"paper_record_count": 0}},
            },
        },
    } in messages

    with pytest.raises(AnswerBindingError):
        compile_reply(reply.replace('"r2"', '"r3"'), results)

    summary = results[1].summary
    assert summary is not None
    group_only = results[1].model_copy(
        update={"summary": summary.model_copy(update={"metrics": [grouped_metric]})}
    )
    with pytest.raises(AnswerBindingError):
        compile_reply(reply, [results[0], group_only])


def test_group_table_rejects_a_mix_of_authorized_and_unavailable_fields() -> None:
    results = [
        ResultEnvelope(
            query_run_id="paper-run",
            applied_query=PaperQuerySpec(operation="aggregate", group_by=["degree"]),
            summary=ResultSummary(
                headline="博士论文",
                breakdown=[
                    BreakdownRow(
                        group_key={"degree": "博士"},
                        label="博士",
                        record_count=3,
                        student_count=2,
                    )
                ],
                data_as_of="2026-11-20",
                basis="current_effective_archives",
                scope_student_count=2,
                notice="",
            ),
            pagination=Pagination(page=1, page_size=50, total=3, has_more=False),
        )
    ]
    valid = '<a2ui>\nroot = DataTable("r1", ["degree", "record_count"])\n</a2ui>'
    assert compile_reply(valid, results)[0]["createSurface"] == {
        "surfaceId": "part-1",
        "catalogId": "https://innograd.local/teacher/catalog.json",
        "components": [
            {
                "id": "root",
                "component": "DataTable",
                "run": "r1",
                "fields": ["degree", "record_count"],
            }
        ],
    }

    invalid = valid.replace('"record_count"', '"record_count", "student_id"')
    with pytest.raises(AnswerBindingError) as caught:
        compile_reply(invalid, results)
    assert "student_id" in str(caught.value)
    assert "degree, record_count, student_count" in str(caught.value)


def test_independent_blocks_can_reuse_root_across_split_tags() -> None:
    text = (
        '开头<a2ui>\nroot = Heading("甲")\n</a2ui>'
        '中间<a2ui>\nroot = Text("乙")\n</a2ui>'
        '<a2ui>\nroot = Heading("丙")\n</a2ui>'
    )
    stream = TeacherStream([])
    for token in text:
        stream.feed(token)
    messages = stream.finish()
    replay = compile_reply(text, [])
    assert len([m for m in messages if "createSurface" in m]) == len(replay) == 5
    for index, (kind, label) in enumerate(
        [
            ("Text", "开头"),
            ("Heading", "甲"),
            ("Text", "中间"),
            ("Text", "乙"),
            ("Heading", "丙"),
        ],
        1,
    ):
        body = {
            "surfaceId": f"part-{index}",
            "components": [{"id": "root", "component": kind, "text": label}],
        }
        assert replay[index - 1]["createSurface"] == {
            **body,
            "catalogId": "https://innograd.local/teacher/catalog.json",
        }
        assert replay[index - 1] in messages or any(
            m.get("updateComponents") == body for m in messages
        )
