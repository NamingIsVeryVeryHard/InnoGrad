from datetime import UTC, datetime, timedelta

from app.db import (
    Archive,
    Assignment,
    Decision,
    FollowUp,
    Submission,
    Supervision,
    Task,
    Version,
)
from fastapi.testclient import TestClient
from sqlalchemy import update

SUMMARY = "/api/v1/workbench/summary"
DUPLICATES = "/api/v1/workbench/duplicates"


def test_workbench_summary_matches_full_scope_and_respects_revocation(app_env):
    app, clients, ids = app_env
    visible, hidden = ids["student1"], ids["student2"]
    teacher, manager = ids["teacher"], ids["manager"]
    deadline = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    with app.state.sessions.begin() as session:
        tasks = [
            Task(
                id=f"task-{3 - i}",
                title=f"Task {i}",
                period="2024",
                deadline=deadline,
                reviewer_id=teacher,
                requirements={},
                created_by=manager,
            )
            for i in range(4)
        ]
        session.add_all(tasks)
        session.flush()
        for task in tasks:
            session.add_all(
                [
                    Assignment(task_id=task.id, student_id=sid)
                    for sid in (visible, hidden)
                ]
            )
        for index, status in enumerate(
            [
                "pending_review",
                "archived",
                "approved",
                "returned",
                "pending_review",
                "returned",
                "pending_review",
                "pending_review",
                "pending_review",
                "draft",
            ]
        ):
            ident = f"record-{index:02}"
            version_id = f"{ident}-v1" if status != "draft" else None
            session.add(
                Submission(
                    id=ident,
                    student_id=visible,
                    kind="competition",
                    reviewer_id=teacher,
                    task_id=tasks[index].id if index < 2 else None,
                    status=status,
                    created_at="2024-01-01T01:02:03+00:00",
                    current_version_id=version_id,
                    draft={"form": {"title": "Private draft"}},
                )
            )
            session.flush()
            if version_id:
                session.add(
                    Version(
                        id=version_id,
                        submission_id=ident,
                        number=1,
                        snapshot={
                            "form": {
                                "title": f"Frozen {index}",
                                "award_level": "省级",
                                "contribution": "secret-history",
                            },
                            "file_ids": ["synthetic-file"],
                            "references": [],
                        },
                    )
                )
            if index in (0, 1):
                session.flush()
                session.add(
                    Decision(
                        id=f"{ident}-decision",
                        version_id=version_id,
                        reviewer_id=teacher,
                        outcome="approved",
                        opinion="Formal decision",
                    )
                )
                session.flush()
                session.add(
                    Archive(
                        id=f"{ident}-archive",
                        version_id=version_id,
                        decision_id=f"{ident}-decision",
                    )
                )
                session.get(Submission, ident).effective_archive_id = f"{ident}-archive"
            if index == 0:
                session.add(
                    Version(
                        id=f"{ident}-v2",
                        submission_id=ident,
                        number=2,
                        snapshot={
                            "form": {
                                "title": "Correction V2",
                                "award_level": "省级",
                                "contribution": "secret-history",
                            },
                            "file_ids": ["synthetic-file"],
                            "references": [],
                        },
                    )
                )
                session.get(Submission, ident).current_version_id = f"{ident}-v2"
        session.add_all(
            [
                FollowUp(
                    id="manual-open",
                    student_id=visible,
                    title="Visible manual",
                    text="Follow up",
                    created_by=teacher,
                ),
                FollowUp(
                    id="manual-done",
                    student_id=visible,
                    title="Completed",
                    text="Old",
                    status="done",
                    created_by=teacher,
                ),
                FollowUp(
                    id="manual-hidden",
                    student_id=hidden,
                    title="Hidden manual",
                    text="Private",
                    created_by=teacher,
                ),
            ]
        )
        session.execute(
            update(Supervision)
            .where(
                Supervision.student_id == hidden,
                Supervision.teacher_id == teacher,
            )
            .values(valid_to="2024-01-01T00:00:00+00:00")
        )

    assert TestClient(app).get(SUMMARY).status_code == 401
    filters = {
        "all": {"pending_review", "returned", "draft"},
        "pending": {"pending_review"},
        "returned": {"returned"},
    }
    for who in ("teacher", "manager", "student1", "operator"):
        client = clients[who]
        response = client.get(SUMMARY)
        assert response.status_code == 200, response.text
        result = response.json()
        materials = client.get("/api/v1/submissions").json()
        students = client.get("/api/v1/students").json()
        warnings = client.get("/api/v1/warnings").json()
        reminders = client.get("/api/v1/alerts").json()
        expected_reminders = [
            w["id"] for w in warnings if w["status"] in ("open", "tracking")
        ]
        expected_reminders += [r["id"] for r in reminders if r["status"] == "open"]
        assert result["reminder_count"] == len(expected_reminders)
        assert [item["id"] for item in result["reminders"]] == expected_reminders[:3]
        assert result["student_count"] == len(students)
        assert result["archived"] == sum(
            bool(r["effective_archive"]) for r in materials
        )
        assert sum(result["status_counts"].values()) == len(materials)
        assert result["status_counts"].get("archived", 0) == (
            0 if who == "operator" else 1
        )
        for key, statuses in filters.items():
            expected = [r["id"] for r in materials if r["status"] in statuses]
            group = result["todos"][key]
            assert group["count"] == len(expected)
            assert [r["id"] for r in group["items"]] == expected[:4]
        legacy_tasks = client.get("/api/v1/me/tasks").json()
        assert result["task_count"] == len(legacy_tasks)
        assert [t["id"] for t in result["tasks"]] == [t["id"] for t in legacy_tasks[:3]]
        if who != "operator":
            for task in result["tasks"]:
                assert task["done"] == sum(
                    r["task_id"] == task["id"] and bool(r["effective_archive"])
                    for r in materials
                )
                assert task["total"] == (2 if who == "manager" else 1)
            item = result["todos"]["pending"]["items"][0]
            assert item["form"]["title"] == "Correction V2"
            assert item["version_number"] == 2
            assert item["has_files"]
        assert "secret-history" not in response.text

    detail = clients["teacher"].get("/api/v1/submissions/record-00").json()
    assert detail["effective_archive"]["version_id"] == "record-00-v1"
    assert detail["current_version_id"] == "record-00-v2"
    with app.state.sessions.begin() as session:
        session.execute(
            update(Supervision)
            .where(Supervision.teacher_id == teacher)
            .values(
                valid_to="2024-01-01T00:00:00+00:00",
            )
        )
    after = clients["teacher"].get(SUMMARY).json()
    assert (
        after["student_count"]
        == after["task_count"]
        == after["reminder_count"]
        == after["archived"]
        == 0
    )
    assert all(not group["items"] for group in after["todos"].values())
    assert clients["teacher"].get("/api/v1/submissions/record-00").status_code == 404


def test_duplicate_lookup_uses_full_live_scope_and_owner_draft(app_env):
    app, clients, ids = app_env
    visible, hidden, teacher = ids["student1"], ids["student2"], ids["teacher"]
    with app.state.sessions.begin() as session:
        for item in range(104):
            ident = f"duplicate-{item:03}"
            student = hidden if item == 1 else visible
            status = "returned" if item == 2 else "pending_review"
            key = "matching" if item in (0, 1, 2, 103) else "nonmatch"
            session.add(
                Submission(
                    id=ident,
                    student_id=student,
                    kind="competition",
                    reviewer_id=teacher,
                    status=status,
                    current_version_id=f"{ident}-v1",
                    created_at=f"{1920 + item}-01-01T00:00:00+00:00",
                    draft={"form": {"competition_key": "edited-key"}},
                )
            )
            session.flush()
            session.add(
                Version(
                    id=f"{ident}-v1",
                    submission_id=ident,
                    number=1,
                    snapshot={
                        "form": {
                            "competition_name": ident,
                            "competition_key": key,
                            "contribution": "private history",
                        },
                        "file_ids": [],
                    },
                )
            )
    teacher_client = clients["teacher"]
    endpoint = f"{DUPLICATES}?submission_id=duplicate-103"
    assert "duplicate-000" not in {
        r["id"] for r in teacher_client.get("/api/v1/submissions").json()
    }
    teacher_matches = teacher_client.get(endpoint)
    assert teacher_matches.status_code == 200, teacher_matches.text
    assert [r["id"] for r in teacher_matches.json()] == [
        "duplicate-002",
        "duplicate-000",
    ]
    assert "private history" not in teacher_matches.text
    assert [r["id"] for r in clients["student1"].get(endpoint).json()] == [
        "duplicate-000"
    ]
    for who in ("student2", "operator"):
        assert clients[who].get(endpoint).status_code == 404
    with app.state.sessions.begin() as session:
        session.execute(
            update(Supervision)
            .where(Supervision.teacher_id == teacher)
            .values(
                valid_to="2024-01-01T00:00:00+00:00",
            )
        )
    assert teacher_client.get(endpoint).status_code == 404
