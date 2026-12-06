"""Create synthetic workbench data or serve one checkout with API timings."""

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter


def seed(database, credentials, versions):
    import json

    from app.db import (
        AIJob,
        Archive,
        Assignment,
        Base,
        Correction,
        Decision,
        FollowUp,
        Submission,
        Supervision,
        Task,
        User,
        Version,
        connect,
    )
    from app.seed import seed as seed_accounts
    from sqlalchemy import select, update

    if database.exists():
        raise FileExistsError(database)
    engine, sessions = connect(f"sqlite:///{database}")
    Base.metadata.create_all(engine)
    passwords = seed_accounts(sessions)
    timestamp = datetime(2024, 1, 1, tzinfo=UTC)
    with sessions.begin() as session:
        users = {user.username: user.id for user in session.scalars(select(User))}
        teacher = users["teacher"]
        visible, hidden = users["student1"], users["student2"]
        session.execute(
            update(Supervision)
            .where(
                Supervision.teacher_id == teacher,
                Supervision.student_id == hidden,
            )
            .values(valid_to=datetime.now(UTC).isoformat())
        )
        session.add(
            Task(
                id="benchmark-task",
                title="Benchmark cultivation task",
                period="2024",
                deadline="2099-01-01T00:00:00+00:00",
                reviewer_id=teacher,
                requirements={"version": "annual-1"},
                created_by=users["manager"],
            )
        )
        session.flush()
        session.add(Assignment(task_id="benchmark-task", student_id=visible))
        for student_id, label in [(visible, "Visible"), (hidden, "Hidden")]:
            session.add(
                FollowUp(
                    student_id=student_id,
                    title=f"{label} reminder",
                    text="Synthetic follow-up",
                    created_by=teacher,
                )
            )
        for index in range(600):
            record_id = f"benchmark-{index:04}"
            student_id = visible if index < 240 else hidden
            status = (
                "pending_review"
                if index >= 238
                else (
                    "archived"
                    if index in (0, 1)
                    else "returned"
                    if index % 5 == 0
                    else "pending_review"
                )
            )
            kind = (
                "competition"
                if index in (0, 239)
                else "annual"
                if index == 1
                else "paper"
            )
            created_at = (timestamp + timedelta(minutes=index)).isoformat()
            session.add(
                Submission(
                    id=record_id,
                    student_id=student_id,
                    reviewer_id=teacher,
                    kind=kind,
                    task_id="benchmark-task" if index == 1 else None,
                    status=status,
                    current_version_id=f"{record_id}-v{versions}",
                    created_at=created_at,
                )
            )
            session.flush()
            for number in range(1, versions + 1):
                form = {
                    "title": f"Benchmark material {index:04} V{number}",
                    "contribution": "x" * 2000,
                }
                if kind == "competition":
                    form.update(
                        competition_key="benchmark-duplicate",
                        award_level="省级",
                        proof_mode="link_only",
                    )
                session.add(
                    Version(
                        id=f"{record_id}-v{number}",
                        submission_id=record_id,
                        number=number,
                        snapshot={
                            "form": form,
                            "file_ids": [],
                            "file_roles": {},
                            "references": [],
                        },
                        created_at=created_at,
                    )
                )
            session.flush()
            if status == "archived":
                decision_id = f"{record_id}-decision"
                session.add(
                    Decision(
                        id=decision_id,
                        version_id=f"{record_id}-v{versions}",
                        reviewer_id=teacher,
                        outcome="approved",
                        opinion="Synthetic",
                    )
                )
                session.flush()
                archive_id = f"{record_id}-archive"
                session.add(
                    Archive(
                        id=archive_id,
                        version_id=f"{record_id}-v{versions}",
                        decision_id=decision_id,
                    )
                )
                session.flush()
                session.get(Submission, record_id).effective_archive_id = archive_id
                if index == 0:
                    session.add(
                        Correction(
                            id="benchmark-correction",
                            submission_id=record_id,
                            archive_id=archive_id,
                            requested_by=visible,
                            reason="Benchmark correction outside the first page",
                        )
                    )
            if index % 4 == 2 and status == "pending_review":
                session.add(
                    AIJob(
                        submission_id=record_id,
                        version_id=f"{record_id}-v{versions}",
                        requested_by=student_id,
                        input_pack={},
                        input_hash="benchmark",
                        config={"mode": "rules"},
                        created_at=created_at,
                    )
                )
    engine.dispose()
    credentials.write_text(
        json.dumps({"username": "teacher", "password": passwords["teacher"]})
    )
    credentials.chmod(0o600)


def serve(port):
    import uvicorn
    from app.main import app

    @app.middleware("http")
    async def timing(request, call_next):
        start = perf_counter()
        response = await call_next(request)
        if request.url.path.startswith("/api/v1/"):
            response.headers["Server-Timing"] = (
                f"app;dur={(perf_counter() - start) * 1000:.3f}"
            )
        return response

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    seed_command = commands.add_parser("seed")
    seed_command.add_argument("database", type=Path)
    seed_command.add_argument("credentials", type=Path)
    seed_command.add_argument("--versions", type=int, choices=(1, 5), default=5)
    serve_command = commands.add_parser("serve")
    serve_command.add_argument("port", type=int)
    args = parser.parse_args()
    if args.command == "seed":
        seed(args.database, args.credentials, args.versions)
    else:
        serve(args.port)
