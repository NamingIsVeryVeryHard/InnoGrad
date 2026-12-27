"""Real student drafts, consent changes and delegated commands in a shared transaction."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import AIJob, Audit, File, Submission, Supervision, User, Version
from app.mcp import commands, domain_submissions, grants
from app.mcp.contracts import Context
from app.mcp.grants import GrantEvent, SubmissionGrant, scope_version

AppEnv = tuple[FastAPI, dict[str, httpx.Client], dict[str, str]]
TOOLS = {spec.name: spec for spec in grants.TOOLS}
CHANGE = "request_grant_change"
VIEW = "get_delegated_submission"
SAVE = "save_delegated_draft"
SUBMIT = "submit_delegated_for_review"
FORM = {
    "title": "代办测试论文",
    "contribution": "实验设计",
    "publication_status": "accepted",
    "acceptance_date": "2026-10-20",
}
record = TypeAdapter(dict[str, object]).validate_python
records = TypeAdapter(list[dict[str, object]]).validate_python


@dataclass
class Case:
    sessions: sessionmaker[Session]
    root: Path
    ids: dict[str, str]
    submission: str
    proof: str

    def context(self, session: Session, actor: str) -> Context:
        user = session.get(User, self.ids[actor])
        assert user
        return Context(session, user, self.root, "http://testserver", client_id="pi")

    def consent(
        self, delegate: str = "teacher", **changes: object
    ) -> dict[str, object]:
        return {
            "submission_id": self.submission,
            "delegate_id": self.ids[delegate],
            "action": "grant",
            "capabilities": ["view", "fill", "submit"],
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "expected_grant_version": 0,
            "expected_version": 1,
            **changes,
        }


@pytest.fixture
def case(app_env: AppEnv) -> Case:
    app, clients, ids = app_env
    client = clients["student1"]
    response = client.post(
        "/api/v1/submissions",
        headers={"Idempotency-Key": str(uuid4())},
        json={"kind": "paper", "reviewer_id": ids["teacher"]},
    )
    assert response.status_code == 201
    ident: str = response.json()["id"]
    url = f"/api/v1/submissions/{ident}"
    upload = client.post(
        url + "/files",
        files={"file": ("proof.pdf", b"%PDF-1.7 synthetic", "application/pdf")},
    )
    assert upload.status_code == 201
    proof: str = upload.json()["id"]
    saved = client.patch(
        url + "/draft",
        json={"expected_lock_version": 0, "form": FORM, "file_ids": [proof]},
    )
    assert saved.status_code == 200
    return Case(app.state.sessions, app.state.test_file_root, ids, ident, proof)


def call(ctx: Context, name: str, args: dict[str, object]) -> dict[str, object]:
    return record(TOOLS[name].execute(ctx, args))


def listing(ctx: Context) -> list[dict[str, object]]:
    return records(call(ctx, "list_grants", {})["items"])


def delegated(grant: dict[str, object], **changes: object) -> dict[str, object]:
    return {
        "submission_id": grant["submission_id"],
        "grant_id": grant["grant_id"],
        "expected_grant_version": grant["grant_version"],
        **changes,
    }


def reject(ctx: Context, name: str, args: dict[str, object], code: int) -> None:
    with pytest.raises(HTTPException) as error:
        call(ctx, name, args)
    assert error.value.status_code == code


def prepare(ctx: Context, name: str, args: dict[str, object]) -> str:
    spec = TOOLS[name]
    assert spec.confirm and spec.write
    payload = dict(args, idempotency_key=str(uuid4()))
    response = record(commands.execute(ctx, spec, payload))
    assert response["status"] == "confirmation_required"
    ctx.session.flush()
    identifier = response["confirmation_id"]
    assert isinstance(identifier, str)
    return identifier


def approve(ctx: Context, name: str, identifier: str) -> dict[str, object]:
    row = commands.owned(ctx, identifier)
    response = commands.decide(
        ctx, row, TOOLS[name], commands.Decision(decision="approve")
    )
    assert record(response)["status"] == "approved"
    assert row.result
    return record(row.result["data"])


def test_confirmed_grant_save_and_submission_preserve_actor_and_target(
    case: Case,
) -> None:
    with case.sessions.begin() as session:
        student = case.context(session, "student1")
        teacher = case.context(session, "teacher")
        initial = scope_version(student)
        confirmation = prepare(student, CHANGE, case.consent())
        assert listing(teacher) == []
        with pytest.raises(HTTPException):
            commands.owned(teacher, confirmation)
        grant = approve(student, CHANGE, confirmation)
        assert scope_version(student) == initial
        assert listing(student) == listing(teacher) == [grant]
        assert listing(case.context(session, "student2")) == []
        assert listing(case.context(session, "manager")) == []
        detail = call(teacher, VIEW, delegated(grant))
        assert record(detail["draft"])["form"] == FORM
        assert [file["id"] for file in records(detail["files"])] == [case.proof]
        assert {"versions", "decisions", "effective_archive", "ai_jobs"}.isdisjoint(
            detail
        )
        version = scope_version(teacher)
        updated = dict(FORM, contribution="算法设计与实验")
        saved = call(teacher, SAVE, delegated(grant, expected_version=1, form=updated))
        assert saved["lock_version"] == 2
        assert scope_version(teacher) == version
        reject(teacher, SAVE, delegated(grant, expected_version=1, form=FORM), 409)
        reject(teacher, SUBMIT, delegated(grant, expected_version=1), 409)
        pending = prepare(teacher, SUBMIT, delegated(grant, expected_version=2))
        assert session.scalar(select(Version)) is None
        submitted = approve(teacher, SUBMIT, pending)
        assert submitted["status"] == "pending_review"
        assert submitted["student_id"] == student.user.id
        assert submitted["delegate_id"] == teacher.user.id
        assert scope_version(teacher) == version
        assert approve(teacher, SUBMIT, pending) == submitted
        assert listing(teacher) == []
        assert listing(student)[0]["active"] is False
        reject(teacher, VIEW, delegated(grant), 404)
    with case.sessions.begin() as session:
        frozen = session.scalars(select(Version)).one()
        snapshot = cast(dict[str, object], frozen.snapshot)
        assert snapshot["form"] == updated
        assert snapshot["file_ids"] == [case.proof]
        assert session.scalars(select(AIJob)).one().version_id == frozen.id
        rows = session.execute(
            select(GrantEvent, Audit, SubmissionGrant)
            .join_from(GrantEvent, Audit, Audit.id == GrantEvent.audit_id)
            .join_from(
                GrantEvent, SubmissionGrant, SubmissionGrant.id == GrantEvent.grant_id
            )
        ).all()
        assert len(rows) == 4
        assert {
            (audit.actor_id, audit.action, event.lock_version)
            for event, audit, _ in rows
        } == {
            (case.ids["student1"], "grant.issued", 1),
            (case.ids["teacher"], "grant.view", 1),
            (case.ids["teacher"], "draft.saved", 1),
            (case.ids["teacher"], "version.submitted", 2),
        }
        for event, audit, consent in rows:
            assert event.grant_version == 1
            assert consent.student_id == case.ids["student1"]
            assert consent.delegate_id == case.ids["teacher"]
            assert consent.submission_id == case.submission
            assert audit.object_id == (
                frozen.id if audit.action == "version.submitted" else case.submission
            )
        sub = session.get(Submission, case.submission)
        assert sub
        sub.status = "returned"
        reject(case.context(session, "teacher"), VIEW, delegated(grant), 404)


def test_independent_capabilities_and_versioned_replacement(case: Case) -> None:
    with case.sessions.begin() as session:
        student = case.context(session, "student1")
        manager = case.context(session, "manager")
        teacher = case.context(session, "teacher")
        empty = scope_version(teacher)
        fill = call(student, CHANGE, case.consent("manager", capabilities=["fill"]))
        assert scope_version(teacher) == empty
        first = scope_version(manager)
        reject(manager, VIEW, delegated(fill), 403)
        reject(manager, SUBMIT, delegated(fill, expected_version=1), 403)
        reject(teacher, VIEW, delegated(fill), 404)
        assert (
            call(manager, SAVE, delegated(fill, expected_version=1, form=FORM))[
                "lock_version"
            ]
            == 2
        )
        view = call(
            student,
            CHANGE,
            case.consent(
                "manager",
                capabilities=["view"],
                expected_grant_version=1,
                expected_version=2,
            ),
        )
        assert view["grant_version"] == 2
        assert scope_version(manager) != first
        assert call(manager, VIEW, delegated(view))["lock_version"] == 2
        reject(manager, SAVE, delegated(fill, expected_version=2, form=FORM), 409)
        reject(manager, SAVE, delegated(view, expected_version=2, form=FORM), 403)
        reject(manager, SUBMIT, delegated(view, expected_version=2), 403)
        reject(manager, VIEW, delegated(view, submission_id=str(uuid4())), 404)
        submit = call(
            student,
            CHANGE,
            case.consent(
                "manager",
                capabilities=["submit"],
                expected_grant_version=2,
                expected_version=2,
            ),
        )
        reject(manager, VIEW, delegated(submit), 403)
        reject(manager, SAVE, delegated(submit, expected_version=2, form=FORM), 403)
        pending = prepare(manager, SUBMIT, delegated(submit, expected_version=2))
        assert approve(manager, SUBMIT, pending)["lock_version"] == 3


def test_revoke_invalidates_pending_work_and_cannot_resurrect_old_grant(
    case: Case,
) -> None:
    with case.sessions.begin() as session:
        student = case.context(session, "student1")
        teacher = case.context(session, "teacher")
        grant = call(student, CHANGE, case.consent())
        active = scope_version(teacher)
        pending = prepare(teacher, SUBMIT, delegated(grant, expected_version=1))
        revoke: dict[str, object] = {
            "action": "revoke",
            "delegate_id": teacher.user.id,
            "submission_id": case.submission,
            "expected_grant_version": 1,
        }
        reject(case.context(session, "student2"), CHANGE, revoke, 404)
        revoked = approve(student, CHANGE, prepare(student, CHANGE, revoke))
        assert revoked["active"] is False
        assert revoked["grant_version"] == 2
        assert scope_version(teacher) != active
        assert listing(teacher) == []
        reject(teacher, VIEW, delegated(grant), 404)
        reject(teacher, SAVE, delegated(grant, expected_version=1, form=FORM), 404)
        reject(teacher, SUBMIT, delegated(grant, expected_version=1), 404)
        with pytest.raises(HTTPException):
            approve(teacher, SUBMIT, pending)
        assert session.scalar(select(Version)) is None
        reject(student, CHANGE, revoke, 409)
        fresh = call(student, CHANGE, case.consent(expected_grant_version=2))
        assert fresh["grant_version"] == 3
        assert scope_version(teacher) != active
        reject(teacher, VIEW, delegated(grant), 409)
        assert call(teacher, VIEW, delegated(fresh))["grant_version"] == 3


def test_only_current_student_supervision_and_draft_are_eligible(case: Case) -> None:
    with case.sessions.begin() as session:
        student = case.context(session, "student1")
        reject(case.context(session, "student2"), CHANGE, case.consent(), 404)
        reject(case.context(session, "teacher"), CHANGE, case.consent(), 403)
        reject(case.context(session, "operator"), "list_grants", {}, 403)
        reject(student, CHANGE, case.consent("operator"), 403)
        reject(student, CHANGE, case.consent("student2"), 403)
        reject(student, CHANGE, case.consent(expected_version=0), 409)
        reject(student, CHANGE, case.consent(expected_grant_version=1), 409)
        reject(student, CHANGE, case.consent(expires_at="2001-01-01T00:00:00Z"), 422)
        invalid: list[dict[str, object]] = [
            {"expires_at": None},
            {"expires_at": "2099-01-01T11:00:00"},
            {"capabilities": []},
            {"capabilities": ["view", "view"]},
            {"capabilities": ["edit"]},
            {"student_id": case.ids["student2"]},
        ]
        for changes in invalid:
            with pytest.raises(ValidationError):
                call(student, CHANGE, case.consent() | changes)
        relation = session.scalar(
            select(Supervision).where(
                Supervision.student_id == student.user.id,
                Supervision.teacher_id == case.ids["teacher"],
            )
        )
        assert relation
        relation.valid_to = datetime.now(UTC).isoformat()
        reject(student, CHANGE, case.consent(), 403)
        relation.valid_to = None
        sub = session.get(Submission, case.submission)
        assert sub
        sub.status = "pending_review"
        reject(student, CHANGE, case.consent(), 409)
        assert session.scalar(select(SubmissionGrant)) is None


def test_expiry_supervision_and_role_are_checked_on_every_call(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    with case.sessions.begin() as session:
        student = case.context(session, "student1")
        teacher = case.context(session, "teacher")
        grant = call(student, CHANGE, case.consent())
        initial = scope_version(teacher)
        with monkeypatch.context() as context:
            context.setattr(grants, "now", lambda: grant["expires_at"])
            assert scope_version(teacher) != initial
            assert listing(teacher) == []
            reject(teacher, VIEW, delegated(grant), 404)
        teacher.user.role = "manager"
        reject(teacher, VIEW, delegated(grant), 404)
        teacher.user.role = "teacher"
        teacher.user.enabled = 0
        reject(teacher, VIEW, delegated(grant), 403)
        teacher.user.enabled = 1
        student.user.enabled = 0
        reject(teacher, VIEW, delegated(grant), 404)
        student.user.enabled = 1
        relation = session.scalar(
            select(Supervision).where(
                Supervision.student_id == student.user.id,
                Supervision.teacher_id == teacher.user.id,
            )
        )
        assert relation
        relation.valid_to = datetime.now(UTC).isoformat()
        assert scope_version(teacher) != initial
        assert listing(teacher) == []
        reject(teacher, SAVE, delegated(grant, expected_version=1, form=FORM), 404)
        relation.valid_to = None
        relation.valid_from = datetime.now(UTC).isoformat()
        reject(teacher, SUBMIT, delegated(grant, expected_version=1), 404)
        assert listing(student)[0]["active"] is False


def test_attachments_must_belong_to_both_the_student_and_submission(case: Case) -> None:
    with case.sessions.begin() as session:
        student = case.context(session, "student1")
        teacher = case.context(session, "teacher")
        grant = call(student, CHANGE, case.consent())
        other = Submission(
            student_id=student.user.id, reviewer_id=teacher.user.id, kind="paper"
        )
        session.add(other)
        session.flush()
        attachment = session.get(File, case.proof)
        assert attachment
        for owner, submission in (
            (case.ids["student2"], case.submission),
            (student.user.id, other.id),
        ):
            attachment.owner_id = owner
            attachment.submission_id = submission
            reject(teacher, VIEW, delegated(grant), 422)
            reject(
                teacher,
                SAVE,
                delegated(grant, expected_version=1, form=FORM, file_ids=[case.proof]),
                422,
            )
            reject(teacher, SUBMIT, delegated(grant, expected_version=1), 422)
        assert session.scalar(select(Version)) is None
        assert len(session.scalars(select(GrantEvent)).all()) == 1


def test_outer_rollback_removes_domain_changes_and_audit_together(case: Case) -> None:
    with case.sessions.begin() as session:
        grant = call(case.context(session, "student1"), CHANGE, case.consent())
    with case.sessions() as session:
        teacher = case.context(session, "teacher")
        call(teacher, SAVE, delegated(grant, expected_version=1, form=FORM))
        call(teacher, SUBMIT, delegated(grant, expected_version=2))
        assert session.scalar(select(Version)) is not None
        session.rollback()
    with case.sessions() as session:
        sub = session.get(Submission, case.submission)
        assert sub and sub.lock_version == 1 and sub.status == "draft"
        assert not session.scalar(select(Version))
        assert not session.scalar(select(AIJob))
        assert not session.scalar(
            select(Audit).where(
                Audit.actor_id == case.ids["teacher"],
                Audit.action.in_(["draft.saved", "version.submitted"]),
            )
        )
        assert len(session.scalars(select(GrantEvent)).all()) == 1


def test_expiry_during_a_save_rolls_back_the_inner_commit(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    save = domain_submissions.save_draft

    def save_at_deadline(ctx: Context, args: domain_submissions.SaveDraft) -> object:
        result = save(ctx, args)
        monkeypatch.setattr(grants, "now", lambda: grant["expires_at"])
        return result

    monkeypatch.setattr(domain_submissions, "save_draft", save_at_deadline)
    with case.sessions.begin() as session:
        grant = call(case.context(session, "student1"), CHANGE, case.consent())
        reject(
            case.context(session, "teacher"),
            SAVE,
            delegated(grant, expected_version=1, form=FORM),
            403,
        )
    with case.sessions() as session:
        sub = session.get(Submission, case.submission)
        assert sub and sub.lock_version == 1
        assert len(session.scalars(select(GrantEvent)).all()) == 1
        assert (
            session.scalar(
                select(Audit).where(
                    Audit.action == "draft.saved", Audit.actor_id == case.ids["teacher"]
                )
            )
            is None
        )


def test_competing_grant_changes_cannot_replace_newer_consent(case: Case) -> None:
    with case.sessions.begin() as session:
        call(case.context(session, "student1"), CHANGE, case.consent())

    def change(capability: str) -> int:
        try:
            with case.sessions.begin() as session:
                call(
                    case.context(session, "student1"),
                    CHANGE,
                    case.consent(
                        capabilities=[capability],
                        expected_grant_version=1,
                    ),
                )
                return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(change, ["view", "fill"])) == [200, 409]
    with case.sessions() as session:
        assert session.scalars(select(SubmissionGrant)).one().version == 2
        assert len(session.scalars(select(GrantEvent)).all()) == 2
