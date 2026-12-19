"""Serve an isolated prototype build with synthetic reviewed papers."""

import runpy
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

server = runpy.run_path("tests/assessment_browser_server.py")
from app.db import Archive, Decision, Submission, User, Version
from app.main import create_app
from app.seed import seed
from app.submissions.forms import default_requirements_for_kind


def reference_app(*args, **kwargs):
    app = create_app(*args, **kwargs)
    app.router.routes[:] = [
        route for route in app.routes if getattr(route, "name", None) != "frontend"
    ]
    app.mount("/", StaticFiles(directory=Path(sys.argv[1]), html=True), name="frontend")
    return app


def seed_references(factory):
    credentials = seed(factory)
    with factory.begin() as session:
        users = {user.username: user.id for user in session.scalars(select(User))}
        for title, year, status in [
            ("合成论文甲", 2026, "archived"),
            ("合成论文乙", 2026, "archived"),
            ("往年论文", 2024, "archived"),
            ("发表时间待核论文", 2026, "archived"),
            ("待补正论文", 2026, "returned"),
        ]:
            date = f"{year}-05-10"
            stamp = date + "T12:00:00+00:00"
            form = {
                "title": title,
                "publication_status": "published",
                "publication_date": date,
                "journal": "合成期刊",
                "grade": "CCF-A",
                "author_order": 1,
                "author_identity": "first_author",
                "authors": [{"name": "演示学生一", "order": 1}],
                "paper_type": "long",
                "affiliation": "ecnu",
                "contribution": "完成实验",
                "period": str(year),
            }
            if title == "发表时间待核论文":
                form["acceptance_date"] = form.pop("publication_date")
            draft = {
                "form": form,
                "file_ids": [],
                "file_roles": {},
                "reference_ids": [],
            }
            record = Submission(
                student_id=users["student1"],
                reviewer_id=users["teacher"],
                kind="paper",
                status=status,
                draft=draft,
                created_at=stamp,
            )
            session.add(record)
            session.flush()
            version = Version(
                submission_id=record.id,
                number=1,
                created_at=stamp,
                snapshot={
                    "form": form,
                    "file_ids": [],
                    "file_roles": {},
                    "references": [],
                    "late": False,
                    "period": str(year),
                    "review_workflow": "manual",
                    "requirements": default_requirements_for_kind("paper"),
                },
            )
            session.add(version)
            session.flush()
            record.current_version_id = version.id
            decision = Decision(
                version_id=version.id,
                reviewer_id=record.reviewer_id,
                outcome="approved" if status == "archived" else "returned",
                opinion="合成审核意见",
                created_at=stamp,
            )
            session.add(decision)
            session.flush()
            if status == "archived":
                archive = Archive(
                    version_id=version.id, decision_id=decision.id, created_at=stamp
                )
                session.add(archive)
                session.flush()
                record.effective_archive_id = archive.id
    return credentials


with (
    patch("app.main.create_app", reference_app),
    patch("app.seed.seed", seed_references),
):
    server["main"]()
