"""在独立 SQLite 数据库上回放旧年度报告待办的迁移。"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text
from starlette.requests import Request

from app.access import finish, replay
from app.db import (
    AIJob,
    AnnualReview,
    Audit,
    Idempotency,
    Submission,
    User,
    Version,
    connect,
    now,
    uid,
)
from app.submissions.api import Appeal


def _issue(ident, state="disputed"):
    return {
        "id": ident,
        "state": state,
        "student_note": "第 2 页，附件已说明。",
        "evidence": [{"file_id": "original", "page_number": 2}],
        "decision": {"opinion": "核对完成"}
        if state in ("approved", "returned")
        else None,
    }


def _review(session, sub, version_id, number, issues):
    session.add(
        Version(id=version_id, submission_id=sub.id, number=number, snapshot={})
    )
    session.flush()
    job = AIJob(
        submission_id=sub.id,
        version_id=version_id,
        requested_by=sub.student_id,
        input_pack={},
        input_hash="x",
        config={},
    )
    session.add(job)
    session.flush()
    session.add(
        AnnualReview(version_id=version_id, job_id=job.id, issues=issues, disputed=True)
    )
    sub.current_version_id = version_id


def _legacy_appeal_audit(session, actor_id, version_id):
    session.execute(
        text(
            "INSERT INTO audit_logs (id, actor_id, action, object_id, created_at) "
            "VALUES (:id, :actor, 'annual_review.appealed', :version, :time)"
        ),
        {"id": uid(), "actor": actor_id, "version": version_id, "time": now()},
    )


def _appeal(session, student, submission_id, version_id, issue, lock):
    request = Request(
        {
            "type": "http",
            "scheme": "http",
            "server": ("test", 80),
            "query_string": b"",
            "path": f"/api/v1/submissions/{submission_id}/annual-review/appeal",
            "headers": [(b"idempotency-key", str(lock).encode())],
        }
    )
    body = Appeal(
        version_id=version_id,
        issue_id=issue["id"],
        note=issue["student_note"],
        expected_lock_version=lock,
    )
    _, receipt = replay(session, request, student, body.model_dump())
    _legacy_appeal_audit(session, student.id, version_id)
    finish(session, receipt, {"state": "disputed", "lock_version": lock + 1})


def test_upgrade_returns_only_current_unappealed_conflicts(tmp_path, monkeypatch):
    backend = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'old.db'}")
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "migrations"))
    command.upgrade(config, "eb49a82df306")
    engine, factory = connect()
    mixed = [
        _issue("自动"),
        _issue("申诉"),
        _issue("已裁定", "approved"),
        _issue("退回", "returned"),
        _issue("补证", "needs_evidence"),
    ]
    automatic = _issue("同一疑点")
    with factory() as session:
        student = User(
            id="student",
            name="学生",
            username="student",
            role="student",
            password_hash="x",
        )
        session.add(student)
        session.flush()
        for ident, status, issues in [
            ("mixed", "pending_review", mixed),
            ("auto", "pending_review", [automatic]),
            ("uncertain", "pending_review", [automatic]),
            ("closed", "approved", [automatic]),
        ]:
            sub = Submission(
                id=ident,
                student_id=student.id,
                reviewer_id=student.id,
                kind="annual",
                status=status,
                lock_version=20,
            )
            session.add(sub)
            session.flush()
            if ident == "auto":
                _review(session, sub, "old", 1, [automatic])
                _appeal(session, student, ident, "old", automatic, 6)
            _review(session, sub, ident, 2, issues)
        _appeal(session, student, "mixed", "mixed", mixed[1], 8)
        _appeal(session, student, "mixed", "mixed", mixed[2], 9)
        _legacy_appeal_audit(session, student.id, "uncertain")
        session.commit()

    command.upgrade(config, "f73c4ad81206")
    with factory() as session:
        results = {
            r.version_id: (r.issues, r.disputed)
            for r in session.scalars(select(AnnualReview))
        }
        converted = {"state": "needs_evidence", "issue_kind": "conflicting_evidence"}
        assert results == {
            "mixed": ([{**mixed[0], **converted}, *mixed[1:]], True),
            "auto": ([{**automatic, **converted}], False),
            "uncertain": ([automatic], True),
            "closed": ([automatic], True),
            "old": ([automatic], True),
        }
        assert session.scalar(select(func.count(Audit.id))) == 4
        assert len(session.scalars(select(Idempotency)).all()) == 3
    engine.dispose()
