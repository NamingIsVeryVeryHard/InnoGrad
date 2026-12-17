import pytest

from app.teacher_agent.contract import BreakdownRow, METRIC_CATALOG, MetricCard, PaperQuerySpec, ResultEnvelope
from app.teacher_agent.privacy import render_agent_response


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


@pytest.mark.parametrize(("group_counts", "count", "students", "text"), [
    ([("博士", 5, 2), ("硕士", 1, 1)], 6, 3,
     "博士发表了 [overview:paper_published_record_count] 篇。硕士发表了 [overview:paper_published_record_count] 篇。"),
    ([("博士", 6, 2)], 6, 2, "博士发表了 6 篇 [overview:paper_published_record_count]。"),
    ([], 0, 0, "博士发表了 [overview:paper_published_record_count] 篇。"),
])
def test_grouped_analysis_guides_to_card_even_when_total_matches_a_group(group_counts, count, students, text):
    overview = paper_result("overview", count, students, group_counts=group_counts)

    analysis, notice = render_agent_response(text, [overview])
    assert analysis is None and notice


@pytest.mark.parametrize(("field", "label"), [("publication_status", "已发表"), ("review_status", "待审核")])
def test_missing_status_group_cannot_claim_the_total(field, label):
    overview = paper_result("overview", 0, 0, group_counts=[], metric="paper_record_count")
    overview = overview.model_copy(update={"applied_query": PaperQuerySpec(group_by=[field])})
    analysis, notice = render_agent_response(f"{label}有 [overview:paper_record_count] 篇。", [overview])
    assert analysis is None and notice


def test_grouped_publication_status_can_cite_its_own_count():
    from app.teacher_agent.contract import QueryPatch

    overview = paper_result("r", 2, 1)
    published = overview.summary.metrics[0].model_copy(update={
        "drilldown_patch": QueryPatch(set_filters=[{"field": "publication_status", "value": "published"}]),
    })
    overview = overview.model_copy(update={
        "applied_query": PaperQuerySpec(group_by=["publication_status"]),
        "summary": overview.summary.model_copy(update={"metrics": [published]}),
    })
    text = "已发表 [r:paper_published_record_count] 篇。已录用 [r:paper_published_record_count] 篇。"
    analysis, notice = render_agent_response(text, [overview])
    assert analysis == "已发表 2 [r] 篇。" and notice


def test_group_names_do_not_hide_totals_for_all_groups_or_generic_nouns():
    from app.teacher_agent.contract import ScholarshipQuerySpec

    papers = paper_result("papers", 6, 3, group_counts=[("博士", 5, 2), ("硕士", 1, 1)])
    text = "博士与硕士共发表 [papers:paper_published_record_count] 篇。"
    assert render_agent_response(text, [papers]) == ("博士与硕士共发表 6 [papers] 篇。", None)
    applications = paper_result("sch", 2, 1)
    definition = METRIC_CATALOG["application_count"]
    applications = applications.model_copy(update={
        "applied_query": ScholarshipQuerySpec(source="applications", application_group="title"),
        "summary": applications.summary.model_copy(update={
            "breakdown": [BreakdownRow(group_key={"title": "奖学金"}, label="奖学金", record_count=1, student_count=1)],
            "metrics": [MetricCard(key="application_count", label=definition.label, value=2,
                                   unit=definition.unit, subject=definition.subject)],
        }),
    })
    text = "共有 [sch:application_count] 份奖学金申请。"
    assert render_agent_response(text, [applications]) == ("共有 2 [sch] 份奖学金申请。", None)


def test_mixed_analysis_keeps_the_list_total_with_its_card():
    overview = paper_result("overview", 6, 3, group_counts=[("博士", 5, 2), ("硕士", 1, 1)])
    listing = paper_result("listing", 2, 1)
    text = (
        "博士发表了 [overview:paper_published_record_count] 篇。"
        "硕士发表了 [listing:paper_published_record_count] 篇。"
        "硕士名单匹配 [listing:paper_published_record_count] 篇。"
    )

    analysis, notice = render_agent_response(text, [overview, listing])
    assert analysis == "硕士发表了 2 [listing] 篇。硕士名单匹配 2 [listing] 篇。"
    assert notice


def test_mixed_groups_keep_verified_references_without_rewriting_the_analysis():
    from app.teacher_agent.contract import ScholarshipQuerySpec

    papers = paper_result("papers", 6, 3, group_counts=[("博士", 5, 2), ("硕士", 1, 1)])
    applications = paper_result("sch", 2, 1, group_counts=[("博士", 2, 1)])
    applications = applications.model_copy(update={
        "applied_query": ScholarshipQuerySpec(source="applications", application_group="degree"),
    })
    text = "论文共 [papers:paper_published_record_count] 篇。申请按学位统计 [sch]。"
    assert render_agent_response(text, [papers, applications]) == ("论文共 6 [papers] 篇。申请按学位统计 [sch]。", None)
