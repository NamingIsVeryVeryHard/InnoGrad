from collections.abc import Callable
from typing import Literal, TypedDict, cast

import pytest
from fastapi import FastAPI
from httpx import Client, Response
from sqlalchemy import select, func

from app.db import (
    AIJob,
    Archive,
    Decision,
    PortraitSnapshot,
    Submission,
    Supervision,
    Version,
    uid,
)
from app.submissions.annual import MAX_ATTEMPTS
from app.worker import run_ai
from app.worker import drain
from test_workflow import env, post, submitted

__all__ = ["env"]


WorkflowEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]
Finding = Literal["non_compliant", "unable_to_determine"]
FINDINGS: tuple[Finding, ...] = ("non_compliant", "unable_to_determine")
FINDING_EXPLANATION = "原件未说明申报人的贡献"
FINDING_SUGGESTION = "请补充本人贡献及其证明材料"


class SubmittedVersion(TypedDict):
    version_id: str
    ai_job_id: str


class ReviewSnapshot(TypedDict):
    file_ids: list[str]


class ReviewPack(TypedDict):
    snapshot: ReviewSnapshot


class ReviewReport(TypedDict):
    automatic_approval: bool
    checks: list[dict[str, object]]
    blocks: list[dict[str, object]]
    limitations: list[str]


ReviewProcessor = Callable[[ReviewPack, object, object], ReviewReport]
WorkflowPost = Callable[[Client, str, dict[str, object]], Response]
workflow_post = cast(WorkflowPost, post)


def prepare(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, object, SubmittedVersion]:
    monkeypatch.setenv("AI_MODE", "agent")
    monkeypatch.setenv("AI_BASE_URL", "https://test-agent.invalid")
    monkeypatch.setenv("REVIEW_WORKFLOW", "agent")
    return cast(tuple[str, str, object, SubmittedVersion], submitted(env))


def report(pack: ReviewPack, _config: object, _root: object) -> ReviewReport:
    fid = pack["snapshot"]["file_ids"][0]

    def check(
        rule: str, evidence: list[dict[str, object]] | None = None
    ) -> dict[str, object]:
        return dict(
            rule_id=rule,
            conclusion="compliant",
            severity="info",
            explanation="fixture",
            evidence=evidence or [],
            limitations=[],
        )

    return {
        "automatic_approval": False,
        "checks": [
            check("ATTACHMENT_READABILITY"),
            check("FORM_COMPLETENESS"),
            check(
                "MATERIAL_EVIDENCE",
                evidence=[
                    {
                        "file_id": fid,
                        "page_number": 1,
                        "paragraph_id": None,
                        "quote": "verified text",
                    }
                ],
            ),
        ],
        "blocks": [
            {
                "file_id": fid,
                "page_number": 1,
                "paragraph_id": None,
                "text": "verified text",
            }
        ],
        "limitations": [],
    }


def finding_report(
    pack: ReviewPack, config: object, root: object, finding: Finding
) -> ReviewReport:
    result = report(pack, config, root)
    check = result["checks"][-1]
    check.update(
        conclusion=finding,
        explanation=FINDING_EXPLANATION,
        suggestion=FINDING_SUGGESTION,
    )
    if finding == "unable_to_determine":
        check["evidence"] = []
    return result


def uncertain_report(pack: ReviewPack, config: object, root: object) -> ReviewReport:
    return finding_report(pack, config, root, "unable_to_determine")


NOTIFICATIONS = "/api/v1/review-notifications"


def notifications(client: Client) -> list[dict[str, object]]:
    response = client.get(NOTIFICATIONS)
    assert response.status_code == 200, response.text
    assert isinstance(response.json(), list)
    return response.json()


def assert_notice(
    notice: dict[str, object],
    submission_id: str,
    version_id: str,
    number: int,
    outcome: str,
) -> None:
    assert isinstance(notice["id"], str) and notice["id"]
    assert isinstance(notice["created_at"], str) and notice["created_at"]
    assert type(notice["version_number"]) is int
    assert notice["read"] is False
    assert notice == {
        "id": notice["id"],
        "submission_id": submission_id,
        "version_id": version_id,
        "version_number": number,
        "title": "测试论文",
        "outcome": outcome,
        "created_at": notice["created_at"],
        "read": False,
    }


def test_private_draft_has_no_review_notification(env: WorkflowEnv) -> None:
    _, clients, ids = env
    student = clients["student1"]
    draft = workflow_post(
        student,
        "/api/v1/submissions",
        {"kind": "paper", "reviewer_id": ids["teacher"]},
    )
    assert draft.status_code == 201, draft.text
    assert notifications(student) == []


def test_only_owner_can_read_and_returned_todo_survives_read(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = env
    student = clients["student1"]
    ident, _, _, first = prepare(env, monkeypatch)
    assert notifications(student) == []
    assert run_ai(app.state.sessions, processor=uncertain_report)
    (notice,) = notifications(student)
    assert_notice(notice, ident, first["version_id"], 1, "returned")
    read_url = f"{NOTIFICATIONS}/{notice['id']}/read"
    other = clients["student2"]
    assert notifications(other) == []
    assert workflow_post(other, read_url, {}).status_code in (403, 404)
    assert notifications(student) == [notice]
    summary = "/api/v1/workbench/summary"
    returned = student.get(summary).json()["todos"]["returned"]
    assert [item["id"] for item in returned["items"]] == [ident]
    for _ in range(2):
        response = workflow_post(student, read_url, {})
        assert response.status_code == 200, response.text
        assert response.json()["read"] is True
        (updated,) = notifications(student)
        assert updated["read"] is True
        assert updated == {**notice, "read": True}
    assert student.get(summary).json()["todos"]["returned"] == returned


def test_pass_auto_archives_and_updates_portrait_once(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, c, ids = env
    ident, fid, draft, result = prepare(env, monkeypatch)
    assert run_ai(app.state.sessions, processor=report)
    assert (
        c["student1"].get("/api/v1/submissions/" + ident).json()["status"] == "approved"
    )
    drain(app.state.sessions)
    drain(app.state.sessions)
    row = c["student1"].get("/api/v1/submissions/" + ident).json()
    assert row["status"] == "archived"
    assert row["decisions"][0]["actor_type"] == "agent"
    assert row["decisions"][0]["ai_job_id"] == result["ai_job_id"]
    (notice,) = notifications(c["student1"])
    assert_notice(notice, ident, result["version_id"], 1, "archived")
    portrait = (
        c["student1"].get("/api/v1/students/" + ids["student1"] + "/portrait").json()
    )
    assert (
        portrait["records"][0]["facts"][0]["verification"]
        == "agent_approved_submission"
    )
    assert portrait["records"][0]["ai_job_id"] == result["ai_job_id"]
    assert not run_ai(app.state.sessions, processor=report)
    with app.state.sessions() as s:
        for model in (Decision, Archive, PortraitSnapshot):
            assert s.scalar(select(func.count()).select_from(model)) == 1


@pytest.mark.parametrize("finding", FINDINGS)
def test_material_findings_return_submission_and_student_can_resubmit(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch, finding: Finding
) -> None:
    app, clients, _ = env
    student = clients["student1"]
    ident, fid, _, first = prepare(env, monkeypatch)
    url = f"/api/v1/submissions/{ident}"

    def process(pack: ReviewPack, config: object, root: object) -> ReviewReport:
        return finding_report(pack, config, root, finding)

    assert run_ai(app.state.sessions, processor=process)
    drain(app.state.sessions)
    job = student.get(f"/api/v1/ai-jobs/{first['ai_job_id']}").json()
    assert job["status"] == "succeeded"
    assert job["material_review"]["state"] == "student_action_required"
    assert job["student_action_required"] is True
    assert job["student_action"]["action"] == "edit_and_resubmit"
    assert job["institution_required"] is False
    assert job["historical_only"] is False
    check = job["result"]["checks"][-1]
    assert check["conclusion"] == finding
    assert check["explanation"] == FINDING_EXPLANATION
    assert check["suggestion"] == FINDING_SUGGESTION

    returned = student.get(url).json()
    assert returned["status"] == "returned"
    assert returned["effective_archive_id"] is None
    (decision,) = returned["decisions"]
    assert decision["outcome"] == "returned"
    assert decision["actor_type"] == "agent"
    assert decision["ai_job_id"] == first["ai_job_id"]
    assert decision["version_id"] == first["version_id"]
    assert FINDING_EXPLANATION in decision["opinion"]
    assert FINDING_SUGGESTION in decision["opinion"]
    queue = clients["manager"].get("/api/v1/review-queue").json()
    assert not any(
        row["submission_id"] == ident and row["institution_required"] for row in queue
    )

    (notice,) = notifications(student)
    assert_notice(notice, ident, first["version_id"], 1, "returned")
    edited = student.patch(
        url + "/draft",
        json={
            "expected_lock_version": returned["lock_version"],
            "form": {**returned["draft"]["form"], "contribution": "补正后的贡献"},
            "file_ids": [fid],
        },
    )
    assert edited.status_code == 200, edited.text
    submitted_again = workflow_post(
        student,
        url + "/submit",
        {"expected_lock_version": edited.json()["lock_version"]},
    )
    assert submitted_again.status_code == 202, submitted_again.text
    second = submitted_again.json()
    assert notifications(student) == [notice]
    assert second["number"] == 2
    assert second["ai_job_id"] != first["ai_job_id"]
    historical = student.get(f"/api/v1/ai-jobs/{first['ai_job_id']}").json()
    assert historical["historical_only"]
    assert historical["student_action_required"] is False
    assert historical["student_action"] is None
    assert run_ai(app.state.sessions, processor=report)
    drain(app.state.sessions)
    history = notifications(student)
    history.remove(notice)
    (latest,) = history
    assert latest["id"] != notice["id"]
    assert_notice(latest, ident, second["version_id"], 2, "archived")
    archived = student.get(url).json()
    assert archived["status"] == "archived"
    assert archived["effective_archive"]["version_id"] == second["version_id"]
    assert (
        archived["effective_archive"]["snapshot"]["form"]["contribution"]
        == "补正后的贡献"
    )


def test_archived_material_findings_leave_archive_until_student_opens_update(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = env
    student = clients["student1"]
    ident, _, _, version = prepare(env, monkeypatch)
    url = f"/api/v1/submissions/{ident}"
    assert run_ai(app.state.sessions, processor=report)
    drain(app.state.sessions)
    archived = student.get(url).json()
    assert archived["status"] == "archived"

    monkeypatch.setenv("REVIEW_WORKFLOW", "manual")
    rerun = workflow_post(
        clients["teacher"], url + "/ai-jobs", {"version_id": version["version_id"]}
    )
    assert rerun.status_code == 202, rerun.text

    assert run_ai(app.state.sessions, processor=uncertain_report)
    drain(app.state.sessions)
    job = student.get(f"/api/v1/ai-jobs/{rerun.json()['id']}").json()
    assert job["status"] == "succeeded"
    assert job["material_review"]["state"] == "student_action_required"
    assert job["student_action_required"] is True
    assert job["student_action"]["action"] == "progress_update"
    assert job["institution_required"] is False
    assert job["result"]["checks"][-1]["suggestion"] == FINDING_SUGGESTION

    detail = student.get(url).json()
    assert detail["status"] == "archived"
    assert detail["effective_archive"] == archived["effective_archive"]
    assert detail["decisions"] == archived["decisions"]
    update = workflow_post(
        student,
        url + "/updates",
        {"expected_lock_version": detail["lock_version"], "reason": FINDING_SUGGESTION},
    )
    assert update.status_code == 200, update.text
    detail = student.get(url).json()
    assert detail["status"] == "returned"
    assert detail["effective_archive"] == archived["effective_archive"]


@pytest.mark.parametrize(
    "case",
    ["unverifiable_report", "parse_limit", "failed", "interrupted", "empty", "all_na"],
)
def test_technical_exceptions_keep_institution_review_available(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    app, c, _ = env
    ident, _, _, result = prepare(env, monkeypatch)

    def process(pack: ReviewPack, config: object, root: object) -> ReviewReport:
        r = report(pack, config, root)
        if case == "failed":
            raise RuntimeError("model unavailable")
        if case == "unverifiable_report":
            r["checks"][-1]["evidence"] = []
        if case == "parse_limit":
            r["limitations"] = ["truncated document"]
        if case == "empty":
            r["checks"] = []
        if case == "all_na":
            r["checks"][-1]["conclusion"] = "not_applicable"
        return r

    if case == "interrupted":
        with app.state.sessions.begin() as session:
            expired = session.get(AIJob, result["ai_job_id"])
            expired.status = "running"
            expired.attempts = MAX_ATTEMPTS
            expired.lease_until = "2000-01-01T00:00:00+00:00"
    run_ai(app.state.sessions, processor=process)
    drain(app.state.sessions)
    job = c["student1"].get(f"/api/v1/ai-jobs/{result['ai_job_id']}").json()
    assert job["material_review"]["state"] == (
        "failed" if case in ("failed", "interrupted") else "exception"
    )
    assert job["institution_required"] is True
    assert job["student_action_required"] is False
    assert job["student_action"] is None
    row = c["student1"].get("/api/v1/submissions/" + ident).json()
    assert row["status"] == "pending_review" and not row["effective_archive_id"]
    assert row["decisions"] == []
    assert c["manager"].get("/api/v1/review-queue").json()[0]["institution_required"]
    (notice,) = notifications(c["student1"])
    assert_notice(notice, ident, result["version_id"], 1, "institution_required")
    response = workflow_post(
        c["manager"],
        "/api/v1/submissions/" + ident + "/decision",
        {
            "expected_lock_version": row["lock_version"],
            "version_id": result["version_id"],
            "outcome": "returned",
            "opinion": "请补充证据",
        },
    )
    assert response.status_code == 200, response.text


def test_retry_failure_preserves_read_institution_notice(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = env
    student = clients["student1"]
    ident, _, _, result = prepare(env, monkeypatch)

    def fail(_pack: ReviewPack, _config: object, _root: object) -> ReviewReport:
        raise RuntimeError("model unavailable")

    assert run_ai(app.state.sessions, processor=fail)
    (notice,) = notifications(student)
    assert_notice(notice, ident, result["version_id"], 1, "institution_required")
    read = workflow_post(student, f"{NOTIFICATIONS}/{notice['id']}/read", {})
    assert read.status_code == 200, read.text
    assert read.json()["read"] is True
    retry = workflow_post(
        clients["teacher"],
        f"/api/v1/submissions/{ident}/ai-jobs",
        {"version_id": result["version_id"]},
    )
    assert retry.status_code == 202, retry.text
    assert run_ai(app.state.sessions, processor=fail)
    job = student.get(f"/api/v1/ai-jobs/{retry.json()['id']}").json()
    assert job["material_review"]["state"] == "failed"
    assert notifications(student) == [{**notice, "read": True}]


@pytest.mark.parametrize("processor", [report, uncertain_report])
def test_cancelled_response_cannot_decide(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch, processor: ReviewProcessor
) -> None:
    app, c, _ = env
    ident, _, _, result = prepare(env, monkeypatch)
    at_cancel: list[dict[str, object]] = []
    job_url = f"/api/v1/ai-jobs/{result['ai_job_id']}"

    def process(pack: ReviewPack, config: object, root: object) -> ReviewReport:
        cancelled = workflow_post(c["student1"], job_url + "/cancel", {})
        assert cancelled.status_code == 200, cancelled.text
        at_cancel.extend(notifications(c["student1"]))
        return processor(pack, config, root)

    assert run_ai(app.state.sessions, processor=process)
    drain(app.state.sessions)
    detail = c["student1"].get(f"/api/v1/submissions/{ident}").json()
    assert detail["status"] == "pending_review"
    assert detail["decisions"] == []
    job = c["student1"].get(job_url).json()
    assert job["material_review"]["state"] == "cancelled"
    assert job["result"] is None
    (notice,) = at_cancel
    assert_notice(notice, ident, result["version_id"], 1, "institution_required")
    assert notifications(c["student1"]) == at_cancel
    assert job["student_action_required"] is False


@pytest.mark.parametrize("processor", [report, uncertain_report])
def test_superseded_job_cannot_decide(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch, processor: ReviewProcessor
) -> None:
    app, c, _ = env
    ident, _, _, result = prepare(env, monkeypatch)
    url = f"/api/v1/submissions/{ident}"

    def process(pack: ReviewPack, config: object, root: object) -> ReviewReport:
        rerun = workflow_post(
            c["teacher"], url + "/ai-jobs", {"version_id": result["version_id"]}
        )
        assert rerun.status_code == 202, rerun.text
        return processor(pack, config, root)

    assert run_ai(app.state.sessions, processor=process)
    detail = c["student1"].get(url).json()
    assert detail["status"] == "pending_review"
    assert detail["decisions"] == []
    superseded = c["student1"].get(f"/api/v1/ai-jobs/{result['ai_job_id']}").json()
    assert superseded["status"] == "succeeded"
    assert notifications(c["student1"]) == []
    assert superseded["historical_only"]
    assert superseded["student_action_required"] is False
    assert superseded["student_action"] is None
    assert run_ai(app.state.sessions, processor=report)
    drain(app.state.sessions)
    assert c["student1"].get(url).json()["status"] == "archived"


@pytest.mark.parametrize("processor", [report, uncertain_report])
def test_revoked_authorization_transfers_to_institution(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch, processor: ReviewProcessor
) -> None:
    app, c, ids = env
    ident, _, _, _ = prepare(env, monkeypatch)
    with app.state.sessions.begin() as s:
        rel = s.scalar(
            select(Supervision).where(
                Supervision.teacher_id == ids["teacher"],
                Supervision.student_id == ids["student1"],
            )
        )
        rel.valid_to = "2000-01-01T00:00:00+00:00"
    assert run_ai(app.state.sessions, processor=processor)
    assert (
        c["student1"].get("/api/v1/submissions/" + ident).json()["status"]
        == "pending_review"
    )
    assert c["manager"].get("/api/v1/review-queue").json()[0]["institution_required"]


@pytest.mark.parametrize("processor", [report, uncertain_report])
def test_obsolete_version_cannot_decide_current_submission(
    env: WorkflowEnv, monkeypatch: pytest.MonkeyPatch, processor: ReviewProcessor
) -> None:
    app, c, _ = env
    ident, _, _, result = prepare(env, monkeypatch)
    newer_id = uid()
    with app.state.sessions.begin() as s:
        old = s.get(Version, result["version_id"])
        newer = Version(
            id=newer_id, submission_id=ident, number=2, snapshot=old.snapshot
        )
        s.add(newer)
        s.flush()
        sub = s.get(Submission, ident)
        sub.current_version_id = newer_id
        sub.lock_version += 1
    assert run_ai(app.state.sessions, processor=processor)
    drain(app.state.sessions)
    detail = c["student1"].get(f"/api/v1/submissions/{ident}").json()
    assert detail["status"] == "pending_review"
    assert detail["current_version_id"] == newer_id
    assert detail["decisions"] == []
    obsolete = c["student1"].get(f"/api/v1/ai-jobs/{result['ai_job_id']}").json()
    assert obsolete["status"] == "succeeded"
    assert notifications(c["student1"]) == []
    assert obsolete["historical_only"]
    assert obsolete["student_action_required"] is False


def test_decision_failure_rolls_back_job_completion(env, monkeypatch):
    from app.submissions import commands

    app, c, ids = env
    ident, _, _, result = prepare(env, monkeypatch)
    original = commands.apply_auto_decision

    def broken(session, job):
        original(session, job)
        raise RuntimeError("simulated commit path failure")

    monkeypatch.setattr(commands, "apply_auto_decision", broken)
    with pytest.raises(RuntimeError):
        run_ai(app.state.sessions, processor=report)
    with app.state.sessions.begin() as s:
        job = s.get(AIJob, result["ai_job_id"])
        assert job.status == "running" and job.result is None
        assert s.get(Submission, ident).status == "pending_review"
        assert s.scalar(select(func.count()).select_from(Decision)) == 0
        job.lease_until = "2000-01-01T00:00:00+00:00"
    monkeypatch.setattr(commands, "apply_auto_decision", original)
    run_ai(app.state.sessions, processor=report)
    drain(app.state.sessions)
    assert (
        c["student1"].get("/api/v1/submissions/" + ident).json()["status"] == "archived"
    )
