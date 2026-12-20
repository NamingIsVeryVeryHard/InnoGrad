from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import pytest
from app.growth import portraits
from app.db import (
    AIJob,
    Archive,
    Audit,
    Correction,
    Decision,
    Outbox,
    PortraitSnapshot,
    Submission,
    Supervision,
    User,
)
from app.submissions import commands
from app.worker import drain, process_exports
from sqlalchemy import func, select, update
from test_workflow import paper, post


def test_correction_keeps_v1_export_and_revocation_blocks_redownload(app_env):
    app, clients, ids = app_env
    student, teacher, manager = (
        clients[role] for role in ("student1", "teacher", "manager")
    )
    ident, original_file, _ = paper(app_env)
    url = f"/api/v1/submissions/{ident}"
    submit = post(student, url + "/submit", {"expected_lock_version": 1})
    assert submit.status_code == 202, submit.text
    first = submit.json()
    decision_body = {
        "expected_lock_version": first["lock_version"],
        "version_id": first["version_id"],
        "outcome": "approved",
        "opinion": "确认原始材料",
    }
    approved = post(teacher, url + "/decision", decision_body, "approve-v1")
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert student.get(url).json()["effective_archive_id"] is None
    event_url = f"/api/v1/events/{first['event_id']}"
    assert student.get(event_url).json()["status"] == "pending"
    assert drain(app.state.sessions) == 2
    assert student.get(event_url).json()["status"] == "done"
    assert (
        post(teacher, url + "/decision", decision_body, "approve-v1").json()
        == approved.json()
    )
    archived = student.get(url).json()
    original_archive = archived["effective_archive_id"]
    assert original_archive and archived["status"] == "archived"

    correction = post(
        student,
        url + "/corrections",
        {
            "expected_lock_version": archived["lock_version"],
            "reason": "更正题目",
        },
    )
    assert correction.status_code == 201, correction.text
    opened = post(
        manager,
        f"/api/v1/corrections/{correction.json()['id']}/handle",
        {
            "expected_lock_version": correction.json()["lock_version"],
            "outcome": "approve",
            "opinion": "同意更正",
        },
    )
    assert opened.status_code == 200, opened.text
    draft = student.get(url).json()["draft"]
    draft["form"]["title"] = "V2 题目"
    uploaded = student.post(
        url + "/files",
        files={
            "file": ("v2.pdf", b"%PDF-1.7 correction proof", "application/pdf"),
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    new_file = uploaded.json()["id"]
    draft["file_ids"] = [new_file, original_file]
    patched = student.patch(
        url + "/draft",
        json={
            **draft,
            "expected_lock_version": opened.json()["lock_version"],
        },
    )
    assert patched.status_code == 200, patched.text
    second = post(
        student,
        url + "/submit",
        {
            "expected_lock_version": patched.json()["lock_version"],
        },
    )
    assert second.status_code == 202, second.text
    v2 = second.json()["version_id"]

    queue_url = "/api/v1/review-queue"
    queue = teacher.get(queue_url).json()
    assert [(item["version_id"], item["business_status"]) for item in queue] == [
        (v2, "pending_review")
    ]
    assert teacher.get(url).json()["effective_archive_id"] == original_archive
    portrait_url = f"/api/v1/students/{ids['student1']}/portrait"
    assert (
        teacher.get(portrait_url).json()["records"][0]["version_id"]
        == first["version_id"]
    )
    export_urls = {}
    for actor in ("teacher", "student1", "manager"):
        queued = post(
            clients[actor], "/api/v1/exports", {"submission_ids": [ident]}, "export-v1"
        )
        assert queued.status_code == 202, queued.text
        export_urls[actor] = f"/api/v1/exports/{queued.json()['id']}/download"
        assert clients[actor].get(export_urls[actor]).status_code == 409
    assert process_exports(app.state.sessions) == 3
    original = teacher.get(export_urls["teacher"])
    assert original.status_code == 200, original.text
    (record,) = original.json()["records"]
    assert record["archive_id"] == original_archive
    assert (
        record["version_number"] == 1
        and record["snapshot"]["form"]["title"] == "测试论文"
    )
    assert [file["file_id"] for file in record["files"]] == [original_file]

    files = [f"/api/v1/files/{fid}/download" for fid in (original_file, new_file)]
    assert all(teacher.get(path).status_code == 200 for path in files)
    with app.state.sessions.begin() as session:
        session.execute(
            update(Supervision)
            .where(
                Supervision.teacher_id == ids["teacher"],
                Supervision.student_id == ids["student1"],
            )
            .values(valid_to="2000-01-01T00:00:00+00:00")
        )
    assert teacher.get(queue_url).json() == []
    for path in (url, portrait_url, export_urls["teacher"], *files):
        assert teacher.get(path).status_code == 404, path
    assert (
        post(teacher, url + "/decision", decision_body, "approve-v1").status_code == 404
    )
    for actor in ("student1", "manager"):
        assert clients[actor].get(url).json()["current_version_id"] == v2
        assert (
            clients[actor].get(portrait_url).json()["records"][0]["archive_id"]
            == original_archive
        )
        export = clients[actor].get(export_urls[actor])
        assert (
            export.status_code == 200
            and export.json()["records"] == original.json()["records"]
        )
        assert all(clients[actor].get(path).status_code == 200 for path in files)
    assert (
        post(
            teacher, "/api/v1/exports", {"submission_ids": [ident]}, "export-v1"
        ).status_code
        == 404
    )


def test_unconfigured_submission_saves_failed_job_but_rerun_writes_nothing(
    app_env, monkeypatch
):
    app, clients, _ = app_env
    student, teacher = clients["student1"], clients["teacher"]
    ident, _, _ = paper(app_env)
    url = f"/api/v1/submissions/{ident}"
    monkeypatch.setenv("AI_MODE", "agent")
    monkeypatch.setenv("REVIEW_WORKFLOW", "agent")
    submitted = post(student, url + "/submit", {"expected_lock_version": 1})
    assert submitted.status_code == 202, submitted.text
    version = submitted.json()
    assert version["status"] == "pending_review"
    status_url = f"/api/v1/ai-jobs/{version['ai_job_id']}"
    status = student.get(status_url).json()
    assert status["status"] == "failed" and status["mode"] == "disabled"
    assert "待配置" in status["error"]

    body = {"version_id": version["version_id"]}
    rejected = post(teacher, url + "/ai-jobs", body, "rerun-after-config")
    assert rejected.status_code == 422
    unchanged = student.get(url).json()
    assert unchanged["lock_version"] == version["lock_version"]
    assert [job["id"] for job in unchanged["ai_jobs"]] == [version["ai_job_id"]]
    with app.state.sessions() as session:
        assert (
            session.scalar(select(func.count()).where(Audit.action == "ai.requested"))
            == 0
        )

    monkeypatch.setenv("AI_MODE", "rules")
    rerun = post(teacher, url + "/ai-jobs", body, "rerun-after-config")
    assert rerun.status_code == 202, rerun.text
    ready = student.get(url).json()
    assert ready["lock_version"] == version["lock_version"] + 1
    with app.state.sessions() as session:
        failed = session.get(AIJob, version["ai_job_id"])
        pending = session.get(AIJob, rerun.json()["id"])
        assert failed.input_pack == pending.input_pack
        assert failed.input_hash == pending.input_hash


def test_archive_interruption_and_concurrent_retry_preserve_frozen_files(
    app_env, monkeypatch
):
    app, clients, _ = app_env
    student, teacher = clients["student1"], clients["teacher"]
    ident, fid, draft = paper(app_env)
    url = f"/api/v1/submissions/{ident}"
    uploaded = student.post(
        url + "/files",
        files={
            "file": ("second.pdf", b"%PDF-1.7 second proof", "application/pdf"),
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    second_id = uploaded.json()["id"]
    file_ids = [second_id, fid]
    assert (
        student.patch(
            url + "/draft",
            json={
                **draft,
                "file_ids": file_ids,
                "expected_lock_version": 1,
            },
        ).status_code
        == 200
    )
    submitted = post(student, url + "/submit", {"expected_lock_version": 2}).json()
    rerun = post(teacher, url + "/ai-jobs", {"version_id": submitted["version_id"]})
    assert rerun.status_code == 202, rerun.text
    with app.state.sessions() as session:
        original_job = session.get(AIJob, submitted["ai_job_id"])
        retry_job = session.get(AIJob, rerun.json()["id"])
        assert retry_job.input_pack == original_job.input_pack
        assert retry_job.input_hash == original_job.input_hash
        assert [file["id"] for file in retry_job.input_pack["files"]] == file_ids
    lock = student.get(url).json()["lock_version"]
    assert (
        post(
            teacher,
            url + "/decision",
            {
                "expected_lock_version": lock,
                "version_id": submitted["version_id"],
                "outcome": "approved",
                "opinion": "材料完整",
            },
        ).status_code
        == 200
    )
    assert drain(app.state.sessions, limit=1) == 1

    def interrupted(*args):
        original(*args)
        raise RuntimeError("interrupted before archive commit")

    original = portraits.ensure_snapshot
    with monkeypatch.context() as patch:
        patch.setattr(portraits, "ensure_snapshot", interrupted)
        with pytest.raises(RuntimeError, match="interrupted before archive commit"):
            drain(app.state.sessions)
    assert student.get(url).json()["status"] == "approved"
    with app.state.sessions() as session:
        assert session.scalar(select(func.count()).select_from(Archive)) == 0
        assert session.scalar(select(func.count()).select_from(PortraitSnapshot)) == 0
        assert (
            session.scalar(
                select(Outbox.status).where(Outbox.kind == "review.approved")
            )
            == "pending"
        )

    def retry(_):
        return drain(app.state.sessions)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(retry, range(2))) == 1
    assert drain(app.state.sessions) == 0
    record = student.get(url).json()
    assert record["status"] == "archived" and record["effective_archive_id"]
    with app.state.sessions() as session:
        snapshot = session.scalars(select(PortraitSnapshot)).one()
        assert snapshot.archive_id == record["effective_archive_id"]
        assert snapshot.payload["version_id"] == submitted["version_id"]
        assert [
            (item["file_id"], item["name"]) for item in snapshot.payload["files"]
        ] == [
            (second_id, "second.pdf"),
            (fid, "proof.pdf"),
        ]
        assert [item["sha256"] for item in snapshot.payload["files"]] == [
            next(file["sha256"] for file in record["files"] if file["id"] == fid)
            for fid in file_ids
        ]
        for model in (Decision, Archive):
            assert session.scalar(select(func.count()).select_from(model)) == 1
        assert (
            session.scalar(
                select(func.count()).where(
                    Audit.action == "portrait.snapshot_created",
                    Audit.object_id == snapshot.id,
                )
            )
            == 1
        )


def test_direct_commands_reject_revoked_scope(app_env):
    app, clients, ids = app_env
    student, teacher = clients["student1"], clients["teacher"]

    def submit_paper() -> tuple[str, str, dict[str, Any]]:
        sid, _, _ = paper(app_env)
        path = f"/api/v1/submissions/{sid}"
        response = post(student, path + "/submit", {"expected_lock_version": 1})
        assert response.status_code == 202, response.text
        return sid, path, response.json()

    archived_id, archived_path, first = submit_paper()
    approved = post(
        teacher,
        archived_path + "/decision",
        {
            "version_id": first["version_id"],
            "expected_lock_version": first["lock_version"],
            "outcome": "approved",
            "opinion": "材料完整",
        },
    )
    assert approved.status_code == 200, approved.text
    assert drain(app.state.sessions) == 2
    archived = student.get(archived_path).json()
    requested = post(
        student,
        archived_path + "/corrections",
        {
            "expected_lock_version": archived["lock_version"],
            "reason": "修订题目",
        },
    )
    assert requested.status_code == 201, requested.text
    correction = cast(dict[str, Any], requested.json())
    pending_id, _, pending = submit_paper()

    def record_counts(session):
        return [
            session.scalar(select(func.count()).select_from(model))
            for model in (AIJob, Decision, Correction, Audit, Outbox)
        ]

    with app.state.sessions.begin() as session:
        teacher_actor = cast(User, session.get(User, ids["teacher"]))
        manager_actor = cast(User, session.get(User, ids["manager"]))
        before = record_counts(session)
        pending_row = session.get(Submission, pending_id)
        correction_row = session.get(Correction, correction["id"])
        with pytest.raises(commands.CommandError) as invalid_decision:
            commands.decide(
                session,
                teacher_actor,
                pending_id,
                pending["lock_version"],
                pending["version_id"],
                "invalid",
                "通过",
            )
        assert invalid_decision.value.status_code == 422
        with pytest.raises(commands.CommandError) as invalid_correction:
            commands.handle_correction(
                session,
                manager_actor,
                correction["id"],
                correction["lock_version"],
                "invalid",
                "请更正",
            )
        assert invalid_correction.value.status_code == 422
        assert record_counts(session) == before
        with app.state.sessions.begin() as revoke:
            revoke.execute(
                update(Supervision)
                .where(
                    Supervision.student_id == ids["student1"],
                    Supervision.teacher_id.in_((teacher_actor.id, manager_actor.id)),
                )
                .values(valid_to="2000-01-01T00:00:00+00:00")
            )

        def decide() -> None:
            commands.decide(
                session,
                teacher_actor,
                pending_id,
                pending["lock_version"],
                pending["version_id"],
                "approved",
                "通过",
            )

        def rerun() -> None:
            commands.rerun_review(
                session, teacher_actor, pending_id, pending["version_id"]
            )

        def correct() -> None:
            commands.handle_correction(
                session,
                manager_actor,
                correction["id"],
                correction["lock_version"],
                "approve",
                "请更正",
            )

        for action in (decide, rerun, correct):
            with pytest.raises(commands.CommandError) as denied:
                action()
            assert denied.value.status_code == 404
        assert record_counts(session) == before
        assert not session.new and not session.dirty
        assert pending_row.status == "pending_review"
        assert pending_row.lock_version == pending["lock_version"]
        assert correction_row.status == "pending"
        assert (
            session.get(Submission, archived_id).lock_version
            == correction["lock_version"]
        )
