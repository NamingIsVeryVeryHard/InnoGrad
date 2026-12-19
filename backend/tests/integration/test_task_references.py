import json
from typing import Protocol, cast

import pytest
import test_assessments
import test_dsh_achievement_queries
import test_workflow
from httpx import Client
from sqlalchemy.orm import Session, sessionmaker
from test_assessments import midterm
from test_attachment_analysis import upload_document
from test_dsh_achievement_queries import FIXTURES, SubmissionReceipt, submit_record
from test_teacher_agent_conversations import AppEnv
from test_teacher_agent_conversations import post_json as post

from app.db import AttachmentAnalysis, File
from app.seed_scenarios import docx_bytes
from app.submissions.attachment_analysis import run_analysis
from app.submissions.references import ReferenceOptions

Form = dict[str, object]


class AssessmentFixtures(Protocol):
    def make_task(self, env: AppEnv, kind: str, **extra: object) -> str: ...
    def submit(
        self,
        env: AppEnv,
        task_id: str,
        kind: str,
        *,
        form: Form | None = None,
        reference_ids: list[str] = ...,
    ) -> tuple[str, SubmissionReceipt, Form]: ...
    def scholarship(self, **overrides: object) -> Form: ...
    def paper(self) -> Form: ...


class WorkflowFixtures(Protocol):
    def submitted(self, env: AppEnv) -> tuple[str, str, Form, SubmissionReceipt]: ...


class AchievementFixtures(Protocol):
    def archive(
        self, env: AppEnv, submission_id: str, submitted: SubmissionReceipt
    ) -> None: ...


assessments = cast(AssessmentFixtures, test_assessments)
workflow = cast(WorkflowFixtures, test_workflow)
achievements = cast(AchievementFixtures, test_dsh_achievement_queries)

RULE: Form = {
    "reference_kinds": ["research_project"],
    "reference_start": "2026-10-01",
    "reference_end": "2026-10-31",
}


def project(
    env: AppEnv,
    title: str,
    date: str = "2026-10-20",
    *,
    owner: str = "student1",
    approved: bool = True,
) -> tuple[str, SubmissionReceipt]:
    app, clients, ids = env
    fixture = (
        FIXTURES / "software-project-submissions/valid-research-project-minimal.json"
    )
    form: Form = json.loads(fixture.read_text(encoding="utf-8"))["form"]
    form.update(project_name=title, completion_date=date)
    student_env = app, {**clients, "student1": clients[owner]}, ids
    sid, receipt = submit_record(student_env, "research_project", form)
    if approved:
        achievements.archive(env, sid, receipt)
    return sid, receipt


def open_task(env: AppEnv, kind: str) -> str:
    task = assessments.make_task(env, kind, **RULE)
    created = post(
        env[1]["student1"], "/api/v1/submissions", {"kind": kind, "task_id": task}
    )
    assert created.status_code == 201, created.text
    return "/api/v1/submissions/" + created.json()["id"]


def options(student: Client, url: str) -> ReferenceOptions:
    response = student.get(url + "/reference-options")
    assert response.status_code == 200, response.text
    return response.json()


def revise(student: Client, sid: str, title: str) -> SubmissionReceipt:
    url = "/api/v1/submissions/" + sid
    detail = student.get(url).json()
    draft = detail["draft"]
    draft["form"]["project_name"] = title
    saved = student.patch(
        url + "/draft", json={**draft, "expected_lock_version": detail["lock_version"]}
    )
    saved.raise_for_status()
    result = post(
        student,
        url + "/submit",
        {"expected_lock_version": saved.json()["lock_version"]},
    )
    assert result.status_code == 202, result.text
    return result.json()


def return_for_revision(env: AppEnv, sid: str, receipt: SubmissionReceipt) -> None:
    response = post(
        env[1]["teacher"],
        f"/api/v1/submissions/{sid}/decision",
        {
            "version_id": receipt["version_id"],
            "expected_lock_version": receipt["lock_version"],
            "outcome": "returned",
            "opinion": "请补充项目名称",
        },
    )
    response.raise_for_status()


@pytest.mark.parametrize("kind", ["annual", "midterm", "scholarship"])
def test_options_filter_by_owner_kind_and_inclusive_dates(
    app_env: AppEnv, kind: str
) -> None:
    _, clients, _ = app_env
    student = clients["student1"]
    first, version = project(app_env, "期初项目", "2026-10-01")
    last, _ = project(app_env, "期末项目", "2026-10-31")
    project(app_env, "上期项目", "2026-09-30")
    project(app_env, "下期项目", "2026-11-01")
    project(app_env, "其他学生的机密项目", owner="student2")
    paper, _, _, receipt = workflow.submitted(app_env)
    achievements.archive(app_env, paper, receipt)
    url = open_task(app_env, kind)
    assert clients["student2"].get(url + "/reference-options").status_code == 404
    data = options(student, url)
    assert data["kinds"] == ["research_project"]
    assert (data["start"], data["end"]) == ("2026-10-01", "2026-10-31")
    assert sorted(data["selected_ids"]) == sorted([first, last])
    assert data["corrections"] == []
    assert sorted(row["submission_id"] for row in data["eligible"]) == sorted(
        [first, last]
    )
    assert {
        "submission_id": first,
        "kind": "research_project",
        "title": "期初项目",
        "version_id": version["version_id"],
        "version_number": 1,
        "date": "2026-10-01",
    } in data["eligible"]


def test_draft_preserves_omitted_references_and_clears_explicit_empty_list(
    app_env: AppEnv,
) -> None:
    student = app_env[1]["student1"]
    kept, _ = project(app_env, "保留项目")
    removed, _ = project(app_env, "取消项目")
    url = open_task(app_env, "midterm")
    assert set(options(student, url)["selected_ids"]) == {kept, removed}
    saved = student.patch(
        url + "/draft",
        json={"form": midterm(), "reference_ids": [kept], "expected_lock_version": 0},
    )
    saved.raise_for_status()
    form = {**midterm(), "summary": "已完成实验复核"}
    edited = student.patch(
        url + "/draft",
        json={"form": form, "expected_lock_version": saved.json()["lock_version"]},
    )
    edited.raise_for_status()
    detail = student.get(url).raise_for_status().json()
    assert detail["draft"]["form"]["summary"] == form["summary"]
    assert detail["draft"]["reference_ids"] == [kept]
    assert options(student, url)["selected_ids"] == [kept]

    cleared = student.patch(
        url + "/draft",
        json={
            "form": form,
            "reference_ids": [],
            "expected_lock_version": detail["lock_version"],
        },
    )
    cleared.raise_for_status()
    assert student.get(url).raise_for_status().json()["draft"]["reference_ids"] == []
    assert options(student, url)["selected_ids"] == []


def test_refresh_keeps_removed_reference_and_text_after_correction(
    app_env: AppEnv,
) -> None:
    student = app_env[1]["student1"]
    removed, _ = project(app_env, "不相关项目")
    pending, receipt = project(app_env, "待补正项目", approved=False)
    return_for_revision(app_env, pending, receipt)
    url = open_task(app_env, "midterm")
    data = options(student, url)
    assert data["selected_ids"] == [removed]
    (correction,) = data["corrections"]
    assert correction["submission_id"] == pending
    assert correction["version_id"] == receipt["version_id"]
    saved = student.patch(
        url + "/draft",
        json={
            "form": midterm(),
            "reference_ids": [],
            "expected_lock_version": 0,
        },
    )
    saved.raise_for_status()
    assert options(student, url)["selected_ids"] == []
    revised = revise(student, pending, "已补正项目")
    achievements.archive(app_env, pending, revised)
    refreshed = options(student, url)
    assert refreshed["corrections"] == []
    assert refreshed["selected_ids"] == [pending]
    assert {row["submission_id"] for row in refreshed["eligible"]} == {removed, pending}
    assert student.get(url).json()["draft"]["form"]["summary"] == midterm()["summary"]


def test_archived_version_stays_eligible_during_revision_and_frozen_after_submit(
    app_env: AppEnv,
) -> None:
    _, clients, _ = app_env
    student = clients["student1"]
    sid, original = project(app_env, "原项目")
    url = "/api/v1/submissions/" + sid
    request = post(
        student,
        url + "/corrections",
        {
            "expected_lock_version": student.get(url).json()["lock_version"],
            "reason": "更正项目名称",
        },
    )
    request.raise_for_status()
    correction = request.json()
    post(
        clients["manager"],
        f"/api/v1/corrections/{correction['id']}/handle",
        {
            "expected_lock_version": correction["lock_version"],
            "outcome": "approve",
            "opinion": "同意更正",
        },
    ).raise_for_status()
    second = revise(student, sid, "修改中项目")
    return_for_revision(app_env, sid, second)
    report = open_task(app_env, "annual")
    data = options(student, report)
    assert data["corrections"] == []
    (row,) = data["eligible"]
    assert (row["title"], row["version_id"]) == ("原项目", original["version_id"])
    task = assessments.make_task(app_env, "scholarship", **RULE)
    application, _, _ = assessments.submit(
        app_env, task, "scholarship", reference_ids=[sid]
    )
    updated = revise(student, sid, "正式更名项目")
    achievements.archive(app_env, sid, updated)
    (current,) = options(student, report)["eligible"]
    assert current["version_id"] == updated["version_id"]
    detail = clients["teacher"].get(f"/api/v1/submissions/{application}").json()
    (frozen,) = detail["versions"][0]["snapshot"]["references"]
    assert frozen["version_id"] == original["version_id"]
    assert frozen["form"]["project_name"] == "原项目"


def test_scholarship_rejects_ineligible_references(app_env: AppEnv) -> None:
    student = app_env[1]["student1"]
    other, _ = project(app_env, "他人项目", owner="student2")
    outside, _ = project(app_env, "跨期项目", "2026-11-01")
    pending, _ = project(app_env, "审核中项目", approved=False)
    paper, _, _, receipt = workflow.submitted(app_env)
    achievements.archive(app_env, paper, receipt)
    url = open_task(app_env, "scholarship")
    proof = student.post(
        url + "/files",
        files={"file": ("proof.pdf", b"%PDF-1.7 test", "application/pdf")},
    )
    proof.raise_for_status()
    for sid in (other, outside, pending, paper):
        lock = student.get(url).json()["lock_version"]
        response = student.patch(
            url + "/draft",
            json={
                "expected_lock_version": lock,
                "form": assessments.scholarship(),
                "file_ids": [proof.json()["id"]],
                "reference_ids": [sid],
            },
        )
        if response.is_success:
            response = post(
                student,
                url + "/submit",
                {"expected_lock_version": response.json()["lock_version"]},
            )
        assert response.status_code == (404 if sid == other else 422), response.text
    assert student.get(url).json()["versions"] == []


def test_scholarship_excludes_manual_papers_outside_batch_kinds(
    app_env: AppEnv,
) -> None:
    task = assessments.make_task(app_env, "scholarship", **RULE)
    sid, _, _ = assessments.submit(
        app_env,
        task,
        "scholarship",
        form=assessments.scholarship(papers=[assessments.paper()]),
    )
    result = app_env[1]["teacher"].get(f"/api/v1/submissions/{sid}/assessment")
    result.raise_for_status()
    assert result.json()["suggestion"]["scores"]["papers"] == 0


ISSUE_HEADER = "Pak J Med Sci     July - August  2023    Vol. 39   No. 4      www.pjms.org.pk     1029"


@pytest.mark.parametrize(
    ("evidence", "start", "end", "expected", "period"),
    [
        (
            {"发表日期": "2026-06-15"},
            "2026-06-15",
            "2026-06-15",
            "eligible",
            "2026-06-15",
        ),
        ({"发表日期": "2026-02-29"}, "2026-01-01", "2026-12-31", "pending", None),
        (ISSUE_HEADER, "2023-01-01", "2023-12-31", "eligible", "2023-07 至 2023-08"),
        (ISSUE_HEADER, "2023-07-01", "2023-07-31", "pending", "2023-07 至 2023-08"),
        ("References\n" + ISSUE_HEADER, "2023-01-01", "2023-12-31", "pending", None),
        (
            "Pak J Med Sci July - August 2023 Vol. 39",
            "2023-01-01",
            "2023-12-31",
            "pending",
            None,
        ),
        ({"发表年份": "2026年"}, "2026-01-01", "2026-12-31", "eligible", "2026"),
        ({"发表时间": "2024年2月"}, "2024-02-01", "2024-02-29", "eligible", "2024-02"),
        ({"发表日期": "2024-02"}, "2024-02-01", "2024-02-28", "pending", "2024-02"),
        ({"发表时间": "2026"}, "2026-09-01", "2027-08-31", "pending", "2026"),
        ({"录用日期": "2026-10-20"}, "2026-01-01", "2026-12-31", "pending", None),
        ({"发表时间": "2026-13"}, "2026-01-01", "2026-12-31", "pending", None),
        (
            {"发表时间": "2026", "出版日期": "2025"},
            "2026-01-01",
            "2026-12-31",
            "pending",
            None,
        ),
        ({"发表时间": "2025"}, "2026-01-01", "2026-12-31", "outside", None),
    ],
)
def test_annual_publication_evidence(
    app_env: AppEnv,
    evidence: Form | str,
    start: str,
    end: str,
    expected: str,
    period: str | None,
) -> None:
    app, clients, _ = app_env
    student = clients["student1"]
    if isinstance(evidence, str):
        role = "paper_fulltext"
        url, fid = upload_document(app_env, "论文.pdf", b"%PDF-1.7 test")
        sessions: sessionmaker[Session] = app.state.sessions
        with sessions.begin() as session:
            analysis = session.get_one(AttachmentAnalysis, fid)
            analysis.status = "ready"
            analysis.blocks = [
                {
                    "page_number": 1,
                    "text": evidence,
                    "file_id": fid,
                    "sha256": session.get_one(File, fid).sha256,
                }
            ]
    else:
        role = "publication_proof"
        url, fid = upload_document(
            app_env, "论文.docx", docx_bytes("题目：测试论文", evidence)
        )
        assert run_analysis(app.state.sessions, app.state.file_root)
    sid = url.rsplit("/", 1)[1]
    form = {
        "title": "测试论文",
        "contribution": "实验设计",
        "publication_status": "published",
        "acceptance_date": "2026-10-20",
        "publication_date": "",
        "period": "2026",
    }
    student.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": form,
            "file_ids": [fid],
            "file_roles": {fid: role},
        },
    ).raise_for_status()
    submitted = post(student, url + "/submit", {"expected_lock_version": 1})
    submitted.raise_for_status()
    achievements.archive(app_env, sid, submitted.json())
    task = assessments.make_task(
        app_env,
        "annual",
        reference_kinds=["paper"],
        reference_start=start,
        reference_end=end,
    )
    created = post(student, "/api/v1/submissions", {"kind": "annual", "task_id": task})
    created.raise_for_status()
    report = "/api/v1/submissions/" + created.json()["id"]
    data = options(student, report)
    assert data["selected_ids"] == ([sid] if expected == "eligible" else [])
    assert [r["date"] for r in data["eligible"]] == (
        [period] if expected == "eligible" else []
    )
    if expected == "pending":
        (row,) = data["corrections"]
        assert row["submission_id"] == sid and row["date"] == period
        assert "申请更正" in row.get("pending_reason", "")
    else:
        assert data["corrections"] == []
    proof = student.post(
        report + "/files",
        files={"file": ("report.pdf", b"%PDF-1.7 test", "application/pdf")},
    )
    proof.raise_for_status()
    draft = {
        "form": {"summary": "完成实验"},
        "file_ids": [proof.json()["id"]],
        "reference_ids": [sid],
    }
    if expected == "eligible":
        student.patch(
            report + "/draft",
            json={**draft, "expected_lock_version": 0, "reference_ids": []},
        ).raise_for_status()
        assert options(student, report)["selected_ids"] == []
    lock = student.get(report).json()["lock_version"]
    saved = student.patch(
        report + "/draft", json={**draft, "expected_lock_version": lock}
    )
    saved.raise_for_status()
    result = post(
        student,
        report + "/submit",
        {"expected_lock_version": saved.json()["lock_version"]},
    )
    if expected == "eligible":
        assert result.status_code == 202, result.text
        (ref,) = student.get(report).json()["versions"][0]["snapshot"]["references"]
        assert ref["version_id"] == submitted.json()["version_id"]
        assert ref["form"] == form
    else:
        assert result.status_code == 422, result.text
        assert student.get(report).json()["versions"] == []


@pytest.mark.parametrize("kind", ["annual", "scholarship", "midterm"])
def test_repeated_article_keeps_one_frozen_reference(
    app_env: AppEnv, kind: str
) -> None:
    student = app_env[1]["student1"]
    form: Form = {
        "title": "同一篇文章",
        "publication_status": "published",
        "publication_date": "2026-09-01",
        "authors": "张三\n李四",
        "author_order": 1,
        "author_identity": "first_author",
        "contribution": "实验设计",
        "doi": "10.1234/abc",
    }
    registrations: list[str] = []
    for url in ("", "https://example.org/paper"):
        sid, receipt = submit_record(
            app_env, "paper", {**form, "article_url": url}, "paper_fulltext"
        )
        achievements.archive(app_env, sid, receipt)
        registrations.append(sid)
    task = assessments.make_task(
        app_env,
        kind,
        reference_kinds=["paper"],
        reference_start="2026-01-01",
        reference_end="2026-12-31",
    )
    created = post(student, "/api/v1/submissions", {"kind": kind, "task_id": task})
    created.raise_for_status()
    url = "/api/v1/submissions/" + created.json()["id"]
    choices = options(student, url)
    assert choices["selected_ids"] == registrations[:1]
    if kind == "scholarship":
        assert choices["eligible"][0].get("prefill") == {
            "title": "同一篇文章",
            "role": "first",
            "status": "published",
            "source_url": "https://doi.org/10.1234/abc",
        }
    proof = student.post(
        url + "/files",
        files={"file": ("report.pdf", b"%PDF-1.7 test", "application/pdf")},
    )
    proof.raise_for_status()
    forms = {
        "annual": {"summary": "完成研究"},
        "midterm": midterm(),
        "scholarship": assessments.scholarship(),
    }
    draft = {"form": forms[kind], "file_ids": [proof.json()["id"]]}
    student.patch(
        url + "/draft", json={**draft, "expected_lock_version": 0, "reference_ids": []}
    ).raise_for_status()
    assert options(student, url)["selected_ids"] == []
    student.patch(
        url + "/draft",
        json={**draft, "expected_lock_version": 1, "reference_ids": registrations},
    ).raise_for_status()
    post(student, url + "/submit", {"expected_lock_version": 2}).raise_for_status()
    (ref,) = student.get(url).json()["versions"][0]["snapshot"]["references"]
    assert ref["submission_id"] == registrations[0]


def archive_stage(
    env: AppEnv, status: str, *, order: int = 1
) -> tuple[str, SubmissionReceipt]:
    dates = {
        "submitted": {"submission_date": "2025-12-31"},
        "accepted": {"acceptance_date": "2026-01-01"},
        "published": {"publication_date": "2026-12-31"},
    }
    form: Form = {
        "title": "同一篇分阶段登记的论文",
        "publication_status": status,
        **dates[status],
        "authors": "张三\n李四",
        "author_order": order,
        "author_identity": "first_author" if order == 1 else "other_author",
        "contribution": "实验设计",
        "doi": "10.1234/ABC" if status != "published" else "",
        "article_url": "https://doi.org/10.1234/abc" if status == "published" else "",
    }
    sid, receipt = submit_record(env, "paper", form, "paper_fulltext")
    achievements.archive(env, sid, receipt)
    return sid, receipt


def paper_report(
    env: AppEnv, kind: str, start: str = "2026-01-01", end: str = "2026-12-31"
) -> str:
    task = assessments.make_task(
        env, kind, reference_kinds=["paper"], reference_start=start, reference_end=end
    )
    created = post(
        env[1]["student1"], "/api/v1/submissions", {"kind": kind, "task_id": task}
    )
    created.raise_for_status()
    return "/api/v1/submissions/" + created.json()["id"]


@pytest.mark.parametrize("kind", ["annual", "scholarship", "midterm"])
def test_paper_stages_select_and_freeze_one_version(app_env: AppEnv, kind: str) -> None:
    student = app_env[1]["student1"]
    accepted, _ = archive_stage(app_env, "accepted")
    published, receipt = archive_stage(app_env, "published")
    url = paper_report(app_env, kind)
    choices = options(student, url)
    assert choices["selected_ids"] == [published]
    (row,) = choices["eligible"]
    assert row["version_id"] == receipt["version_id"]
    if kind == "scholarship":
        assert "prefill" in row
        assert row["prefill"]["status"] == "published"
    proof = student.post(
        url + "/files",
        files={"file": ("report.pdf", b"%PDF-1.7 test", "application/pdf")},
    ).raise_for_status()
    forms = {
        "annual": {"summary": "完成研究"},
        "midterm": midterm(),
        "scholarship": assessments.scholarship(),
    }
    draft = {"form": forms[kind], "file_ids": [proof.json()["id"]]}
    student.patch(
        url + "/draft",
        json={
            **draft,
            "expected_lock_version": 0,
            "reference_ids": [accepted, published],
        },
    ).raise_for_status()
    assert options(student, url)["selected_ids"] == [published]
    post(student, url + "/submit", {"expected_lock_version": 1}).raise_for_status()
    (ref,) = student.get(url).json()["versions"][0]["snapshot"]["references"]
    assert ref["submission_id"] == published
    assert ref["version_id"] == receipt["version_id"]
    assert ref["form"]["publication_status"] == "published"


def test_stage_priority_applies_only_within_task_dates(app_env: AppEnv) -> None:
    student = app_env[1]["student1"]
    published, _ = archive_stage(app_env, "published")
    accepted, _ = archive_stage(app_env, "accepted")
    submitted, _ = archive_stage(app_env, "submitted")
    for start, end, expected in [
        ("2025-12-31", "2025-12-31", [submitted]),
        ("2025-12-31", "2026-01-01", [accepted]),
        ("2026-01-02", "2026-12-30", []),
        ("2025-12-31", "2026-12-31", [published]),
    ]:
        report = paper_report(app_env, "annual", start, end)
        assert options(student, report)["selected_ids"] == expected


def test_excluded_paper_stays_unchecked_and_single_choice_freezes(
    app_env: AppEnv,
) -> None:
    student = app_env[1]["student1"]
    accepted, receipt = archive_stage(app_env, "accepted")
    task = assessments.make_task(app_env, "annual", reference_kinds=["paper"])
    prior, _, _ = assessments.submit(
        app_env,
        task,
        "annual",
        form={"summary": "录用时提交"},
        reference_ids=[accepted],
    )
    url = paper_report(app_env, "midterm")
    proof = student.post(
        url + "/files",
        files={"file": ("report.pdf", b"%PDF-1.7 test", "application/pdf")},
    ).raise_for_status()
    draft = {"form": midterm(), "file_ids": [proof.json()["id"]]}
    student.patch(
        url + "/draft", json={**draft, "expected_lock_version": 0, "reference_ids": []}
    ).raise_for_status()
    published, _ = archive_stage(app_env, "published")
    old_report = student.get(f"/api/v1/submissions/{prior}").raise_for_status().json()
    (original,) = old_report["versions"][0]["snapshot"]["references"]
    assert original["version_id"] == receipt["version_id"]
    assert original["form"]["publication_status"] == "accepted"
    refreshed = options(student, url)
    assert [row["submission_id"] for row in refreshed["eligible"]] == [published]
    assert refreshed["selected_ids"] == []
    student.patch(
        url + "/draft",
        json={**draft, "expected_lock_version": 1, "reference_ids": [accepted]},
    ).raise_for_status()
    assert options(student, url)["selected_ids"] == [accepted]
    post(student, url + "/submit", {"expected_lock_version": 2}).raise_for_status()
    (ref,) = student.get(url).json()["versions"][0]["snapshot"]["references"]
    assert ref["submission_id"] == accepted
    assert ref["version_id"] == receipt["version_id"]
    assert ref["form"]["publication_status"] == "accepted"


def test_conflicting_author_ranks_remain_available_for_review(app_env: AppEnv) -> None:
    student = app_env[1]["student1"]
    accepted, _ = archive_stage(app_env, "accepted")
    published, _ = archive_stage(app_env, "published", order=2)
    url = paper_report(app_env, "scholarship")
    assert set(options(student, url)["selected_ids"]) == {accepted, published}
