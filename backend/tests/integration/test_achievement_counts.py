import json

import pytest
from sqlalchemy.orm import Session, sessionmaker
from test_dsh_achievement_queries import FIXTURES, submit_record
from test_patent import APPLICATION
from test_task_references import achievements
from test_teacher_agent_conversations import AppEnv

from app.db import User
from app.teacher_agent.contract import (
    AchievementQuerySpec,
    PaperQuerySpec,
    ResultEnvelope,
    apply_patch,
)
from app.teacher_agent.mcp_tools import parse_tool
from app.teacher_agent.queries import materialize


def query(
    app_env: AppEnv, spec: PaperQuerySpec | AchievementQuerySpec
) -> ResultEnvelope:
    app, _, ids = app_env
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions() as session:
        teacher = session.get(User, ids["teacher"])
        assert teacher
        return materialize(
            session, teacher, spec, run_id="counts", data_as_of="2026-12-01"
        )


def test_paper_counts_use_one_status_per_student_and_retain_originals(
    app_env: AppEnv,
) -> None:
    app, clients, ids = app_env
    fixture = FIXTURES / "paper-external-article/valid-submission.json"
    form: dict[str, object] = json.loads(fixture.read_text(encoding="utf-8"))
    original, first = submit_record(app_env, "paper", form, "acceptance_proof")
    achievements.archive(app_env, original, first)
    published = {
        **form,
        "doi": f"https://doi.org/{str(form['doi']).upper()}",
        "publication_status": "published",
        "publication_date": "2026-11-30",
    }
    current, last = submit_record(app_env, "paper", published, "publication_proof")
    achievements.archive(app_env, current, last)
    other_env = app, {**clients, "student1": clients["student2"]}, ids
    other, coauthor = submit_record(other_env, "paper", form, "acceptance_proof")
    achievements.archive(app_env, other, coauthor)

    path = f"/api/v1/students/{ids['student1']}"
    portrait = clients["teacher"].get(path + "/portrait").raise_for_status().json()
    assert portrait["counts"]["paper_records"] == 1
    (record,) = portrait["records"]
    assert record["submission_id"] == current
    assert record["related_submissions"][0]["submission_id"] == original
    growth = clients["teacher"].get(path + "/growth").raise_for_status().json()
    assert growth["counts"]["papers"] == growth["counts"]["archives"] == 1
    assert growth["counts"]["materials"] == 2
    assert growth["unassigned_period_count"] == 1
    assert {row["submission_id"] for row in growth["sources"]} == {original, current}
    assert sum(month["paper"] for month in growth["trend"]) == 1
    assert [d["count"] for d in growth["dimensions"] if d["key"] == "training"] == [1]

    spec = PaperQuerySpec(group_by=["publication_status"], page_size=1)
    result = query(app_env, spec)
    assert result.pagination and result.pagination.total == 2
    assert result.summary
    assert {row.label: row.record_count for row in result.summary.breakdown} == {
        "accepted": 1,
        "published": 1,
    }
    assert result.summary.metrics[0].value == result.summary.metrics[1].value == 2
    assert {s.submission_id for s in result.sources} == {original, current}
    assert all(len(s.files) == 1 for s in result.sources)
    assert set(result.items[0].source_ids) == {first["version_id"], last["version_id"]}
    for row in result.summary.breakdown:
        assert row.drilldown_patch
        target = apply_patch(spec, row.drilldown_patch)
        assert isinstance(target, PaperQuerySpec)
        drilldown = query(app_env, target)
        assert drilldown.pagination and drilldown.pagination.total == 1
        assert {s.submission_id for s in drilldown.sources} == (
            {other} if row.label == "accepted" else {original, current}
        )
    panel = query(
        app_env,
        PaperQuerySpec.model_validate(
            {
                "operation": "portrait",
                "filters": [{"field": "student_id", "value": ids["student1"]}],
            }
        ),
    )
    assert panel.portrait and panel.portrait.counts.paper_records == 1
    assert [paper.submission_id for paper in panel.portrait.records] == [current]
    assert {s.submission_id for s in panel.sources} == {original, current}
    raw = query(app_env, PaperQuerySpec(basis="submitted_latest", operation="list"))
    assert raw.pagination and raw.pagination.total == 3
    assert {s.submission_id for s in raw.sources} == {original, current, other}


def test_growth_counts_only_the_latest_archive_period(app_env: AppEnv) -> None:
    _, clients, ids = app_env
    fixture = FIXTURES / "software-project-submissions/valid-software-registered.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    form: dict[str, object] = data.get("form", data)
    url = f"/api/v1/students/{ids['student1']}/growth"
    teacher = clients["teacher"]
    for period in (None, "2025", "2026"):
        form["period"] = period
        ident, receipt = submit_record(
            app_env, "software_copyright", form, "copyright_certificate"
        )
        achievements.archive(app_env, ident, receipt)
    old = teacher.get(url, params={"period": "2025"}).raise_for_status().json()
    assert old["counts"]["materials"] == len(old["sources"]) == 1
    assert old["counts"]["archives"] == old["counts"]["software_copyrights"] == 0
    assert old["trend"] == [] and old["coverage"] == 0
    latest = teacher.get(url, params={"period": "2026"}).raise_for_status().json()
    assert latest["counts"]["software_copyrights"] == 1
    assert latest["unassigned_period_count"] == 0
    overall = teacher.get(url).raise_for_status().json()
    assert overall["counts"]["archives"] == 1 and len(overall["sources"]) == 3


@pytest.mark.parametrize(
    ("kind", "path", "role"),
    [
        (
            "software_copyright",
            "software-project-submissions/valid-software-registered.json",
            "copyright_certificate",
        ),
        (
            "research_project",
            "software-project-submissions/valid-research-project-minimal.json",
            None,
        ),
        ("competition", "competition-and-exchange/competition-valid.json", None),
        (
            "exchange",
            "competition-and-exchange/exchange-modes.json",
            "presentation_proof",
        ),
    ],
)
def test_archived_achievement_keeps_both_sources(
    app_env: AppEnv,
    kind: str,
    path: str,
    role: str | None,
) -> None:
    data = json.loads((FIXTURES / path).read_text(encoding="utf-8"))
    form: dict[str, object] = (
        next(case["form"] for case in data if case["mode"] == "talk")
        if kind == "exchange"
        else data.get("form", data)
    )
    first, receipt = submit_record(app_env, kind, form, role)
    achievements.archive(app_env, first, receipt)
    if kind == "software_copyright":
        form["software_name"] = "更正软件名称"
    second, receipt = submit_record(app_env, kind, form, role)
    achievements.archive(app_env, second, receipt)
    spec = AchievementQuerySpec.model_validate({"domain": kind, "page_size": 1})
    result = query(app_env, spec)
    assert result.pagination and result.pagination.total == 1
    assert result.summary and result.summary.metrics[0].value == 1
    assert {source.submission_id for source in result.sources} == {first, second}
    assert set(result.items[0].source_ids) == {s.version_id for s in result.sources}
    students = query(app_env, spec.model_copy(update={"distinct_subject": "student"}))
    (student,) = students.items
    assert student.item_kind == "student_summary"
    assert student.matched_record_count == 1 and len(student.source_ids) == 2
    raw = query(app_env, spec.model_copy(update={"basis": "submitted_latest"}))
    assert raw.pagination and raw.pagination.total == 2


def test_patent_query_uses_grant_and_links_original_application(
    app_env: AppEnv,
) -> None:
    _, clients, ids = app_env
    original, first = submit_record(
        app_env, "patent", APPLICATION, "patent_application"
    )
    achievements.archive(app_env, original, first)
    grant = {
        **APPLICATION,
        "patent_status": "granted",
        "grant_number": "CN123456789B",
        "grant_date": "2025-06-07",
    }
    current, last = submit_record(app_env, "patent", grant, "patent_certificate")
    arguments = {
        "year": 2024,
        "application_number": APPLICATION["application_number"],
        "patent_status": "granted",
    }
    _, spec = parse_tool("list_patents", arguments, public=True)
    assert isinstance(spec, AchievementQuerySpec)
    assert spec.time_range and spec.time_range.field == "application_date"
    assert not query(app_env, spec).items
    _, pending = parse_tool(
        "list_patents", {**arguments, "review_status": "pending_review"}
    )
    assert isinstance(pending, AchievementQuerySpec)
    assert query(app_env, pending).items[0].source_ids == [last["version_id"]]
    achievements.archive(app_env, current, last)
    result = query(app_env, spec)
    assert result.summary
    assert {m.key: m.value for m in result.summary.metrics} == {
        "patent_record_count": 1,
        "patent_student_count": 1,
    }
    (item,) = result.items
    assert item.item_kind == "achievement_record"
    assert item.submission_id == current and item.title == APPLICATION["title"]
    assert item.fields["grant_number"] == grant["grant_number"]
    assert item.fields["inventor_order"] == 2
    assert {s.submission_id for s in result.sources} == {original, current}
    path = f"/api/v1/students/{ids['student1']}"
    portrait = clients["teacher"].get(path + "/portrait").raise_for_status().json()
    assert portrait["counts"]["patent_records"] == 1
    assert portrait["records"][0]["submission_id"] == current
    panel = query(
        app_env,
        PaperQuerySpec.model_validate(
            {
                "operation": "portrait",
                "filters": [{"field": "student_id", "value": ids["student1"]}],
            }
        ),
    )
    assert panel.portrait and panel.portrait.counts.patent_records == 1
    assert {(source.kind, source.submission_id) for source in panel.sources} == {
        ("patent", original),
        ("patent", current),
    }
    growth = clients["teacher"].get(path + "/growth").raise_for_status().json()
    assert growth["counts"]["patents"] == 1
    assert sum(month["patent"] for month in growth["trend"]) == 1
