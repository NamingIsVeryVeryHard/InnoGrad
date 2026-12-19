import json
from typing import Protocol, cast

import pytest
import test_assessments
import test_dsh_achievement_queries
import test_workflow
from httpx import Client
from test_assessments import midterm
from test_dsh_achievement_queries import FIXTURES, SubmissionReceipt, submit_record
from test_teacher_agent_conversations import AppEnv
from test_teacher_agent_conversations import post_json as post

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
