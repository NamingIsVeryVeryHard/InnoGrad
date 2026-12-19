import json
import hashlib
from datetime import date, datetime, timezone
from pathlib import Path
from typing import cast, get_args

import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from app.submissions.forms import SubmissionKind
from app.teacher_agent.answer import AnswerBindingError
from app.teacher_agent.mcp_tools import parse_tool
from app.teacher_agent.native_ui import compile_reply
from app.teacher_agent.queries import materialize
from test_teacher_agent_conversations import AppEnv
from app.seed_scenarios import seed_scenarios, STUDENTS, ident
from app.db import (
    User,
    Submission,
    File,
    Archive,
    GrowthEntry,
    WarningAction,
    StudentProfile,
)
from app.growth.overview import dashboard_data
from app.growth.warnings import warnings_for
from app.access import verify
import test_workflow

env = test_workflow.env


def test_seeded_cohort_is_complete_scoped_and_idempotent(env, tmp_path):
    app, c, ids = env
    root = app.state.test_file_root
    bundle = tmp_path / "cohort"
    before = c["student1"].get("/api/v1/submissions").json()
    result = seed_scenarios(app.state.sessions, root, bundle, date(2026, 11, 2))
    assert result["status"] == "created"
    assert result["students"] == 12 and result["files"] >= 35
    accounts = json.loads((bundle / "accounts.json").read_text())
    assert (bundle / "accounts.json").stat().st_mode & 0o777 == 0o600
    with app.state.sessions() as s:
        profiles = s.scalars(
            select(StudentProfile).where(
                StudentProfile.user_id.in_([ident(f"s{i + 1:02}") for i in range(12)])
            )
        ).all()
        assert sum(p.degree == "博士" for p in profiles) == 6
        assert sum(p.degree == "硕士" for p in profiles) == 6
        assert all(
            p.major == ("智能教育" if p.degree == "博士" else "人工智能")
            for p in profiles
        )
        manager = s.get(User, ids["manager"])
        student = s.get(User, ident("s01"))
        assert verify(accounts[0]["password"], student.password_hash)
        overview = dashboard_data(s, manager, student.id)
        assert overview["coverage"] == 6 and overview["counts"]["archives"] >= 3
        filtered = dashboard_data(s, manager, student.id, "2026—2027")
        assert filtered["counts"]["materials"] >= filtered["counts"]["archives"]
        assert len(overview["trend"]) >= 3
        warnings = warnings_for(
            s, manager, datetime(2026, 11, 2, 4, tzinfo=timezone.utc)
        )
        assert {
            "overdue",
            "due_soon",
            "returned",
            "agent_exception",
            "goal_overdue",
        } <= {w["kind"] for w in warnings}
        assert {"open", "tracking", "dismissed", "cleared"} <= {
            w["status"] for w in warnings
        }
        for file in s.scalars(
            select(File).where(
                File.owner_id.in_([ident(f"s{i + 1:02}") for i in range(12)])
            )
        ):
            assert (
                hashlib.sha256((root / file.storage_key).read_bytes()).hexdigest()
                == file.sha256
            )
        hashes = {u.username: u.password_hash for u in s.scalars(select(User))}
        archive_count = s.scalar(select(func.count()).select_from(Archive))
    assert (
        seed_scenarios(app.state.sessions, root, bundle, date(2026, 11, 2))["status"]
        == "already_loaded"
    )
    with app.state.sessions() as s:
        assert hashes == {u.username: u.password_hash for u in s.scalars(select(User))}
        assert s.scalar(select(func.count()).select_from(Archive)) == archive_count
    assert c["student1"].get("/api/v1/submissions").json() == before
    from fastapi.testclient import TestClient

    new_client = TestClient(app)
    response = new_client.post(
        "/api/v1/auth/login",
        json={"username": accounts[0]["username"], "password": accounts[0]["password"]},
    )
    assert response.status_code == 200
    assert len(new_client.get("/api/v1/students").json()) == 1
    assert (
        new_client.get("/api/v1/students/" + ident("s02") + "/growth").status_code
        == 404
    )
    assert (
        new_client.get("/api/v1/students/" + ident("s01") + "/growth").json()[
            "coverage"
        ]
        == 6
    )


def test_seed_failure_rolls_back_database_and_files(env, tmp_path, monkeypatch):
    from app import seed_scenarios as mod

    app, c, ids = env
    root = app.state.test_file_root
    bundle = tmp_path / "failed"

    def broken(*args):
        raise RuntimeError("fixture failure")

    monkeypatch.setattr(mod, "ensure_snapshot", broken)
    import pytest

    with pytest.raises(RuntimeError):
        mod.seed_scenarios(app.state.sessions, root, bundle, date(2026, 11, 2))
    with app.state.sessions() as s:
        assert s.get(User, ident("s01")) is None
        assert s.scalar(select(func.count()).select_from(Submission)) == 0
    assert not bundle.exists() and list(root.iterdir()) == []


def test_rich_cohort_has_distinct_papers_and_all_review_stages(
    env: AppEnv, tmp_path: Path
) -> None:
    app, _, _ = env
    seed_scenarios(
        app.state.sessions,
        app.state.test_file_root,
        tmp_path / "rich",
        date(2026, 11, 22),
        rich=True,
    )
    stages = {"draft", "pending_review", "returned", "approved", "archived"}
    expected = {
        (f"{year}级", kind, status)
        for year in range(2023, 2027)
        for kind in get_args(SubmissionKind)
        for status in stages
    }
    with Session(app.state.engine) as session:
        records = session.execute(
            select(StudentProfile.year, Submission.kind, Submission.status).join(
                Submission, Submission.student_id == StudentProfile.user_id
            )
        )
        assert expected <= {(year, kind, status) for year, kind, status in records}
        papers = session.scalars(
            select(Submission).where(Submission.kind == "paper")
        ).all()
        forms = [cast(dict[str, object], paper.draft["form"]) for paper in papers]
        for field in ("title", "doi"):
            assert len({form[field] for form in forms if form[field]}) == len(papers)
        assert all(
            form["authors"] and form["journal"] and form["contribution"]
            for form in forms
        )
        assert {form["publication_status"] for form in forms} == {
            "submitted",
            "accepted",
            "published",
        }

        teacher = session.get(User, env[2]["teacher"])
        assert teacher
        _, spec = parse_tool("get_student_portrait", {"student_name": STUDENTS[0][0]})
        result = materialize(
            session, teacher, spec, run_id="profile", data_as_of="2026-11-22T00:00:00Z"
        )
        assert result.portrait and result.portrait.student_name == STUDENTS[0][0]
        with pytest.raises(AnswerBindingError, match="simulation"):
            compile_reply(
                '<a2ui>\nroot = DataTable("r1", ["title", "simulation", "doi"])\n</a2ui>',
                [result],
            )
        messages = compile_reply(
            '<a2ui>\nroot = DataTable("r1", ["title", "doi"])\n</a2ui>',
            [result],
        )
        assert messages[0]["createSurface"] == {
            "surfaceId": "part-1",
            "catalogId": "https://innograd.local/teacher/catalog.json",
            "components": [
                {
                    "id": "root",
                    "component": "DataTable",
                    "run": "r1",
                    "fields": ["title", "doi"],
                }
            ],
        }
