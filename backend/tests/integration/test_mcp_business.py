"""Exercise the business tools with the gateway's authenticated context and test DB."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
import test_annual_worker_delivery as delivery
import test_workflow
from fastapi import FastAPI, HTTPException
from httpx import Client
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from test_assessment_batch import applications
from test_assessment_batch import item as batch_item

from app import worker
from app.assessments.rules import SCORE_FIELDS
from app.db import AIJob, Supervision, User, Version
from app.mcp.business import TOOLS
from app.mcp.contracts import ALL, MANAGER, STAFF, STUDENT, Context

Env = tuple[FastAPI, dict[str, Client], dict[str, str]]
Record = dict[str, object]
env = test_workflow.env
annual = delivery.annual
CATALOG = {item.name: item for item in TOOLS}
drain = cast(Callable[[sessionmaker[Session]], int], worker.drain)
process_exports = cast(Callable[[sessionmaker[Session]], int], worker.process_exports)


def call(env: Env, account: str, name: str, **arguments: object) -> Record:
    app, _, ids = env
    item = CATALOG[name]
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions() as session:
        actor = session.get(User, ids[account])
        assert actor and actor.role in item.roles
        ctx = Context(
            session, actor, Path(app.state.file_root), "http://testserver", app=app
        )
        result = item.execute(ctx, arguments)
        assert isinstance(result, dict)
        json.dumps(result, allow_nan=False)
        session.commit()
        return cast(Record, result)


def rows(report: Record, key: str = "items") -> list[Record]:
    return cast(list[Record], report[key])


def create_paper(env: Env, owner: str = "student1") -> tuple[str, str]:
    created = call(
        env, owner, "create_draft", kind="paper", reviewer_id=env[2]["teacher"]
    )
    sid = str(created["id"])
    file_id = upload(env, sid, owner)
    return sid, file_id


def upload(env: Env, sid: str, owner: str = "student1") -> str:
    result = env[1][owner].post(
        f"/api/v1/submissions/{sid}/files",
        files={"file": ("proof.pdf", b"%PDF-1.7 synthetic", "application/pdf")},
    )
    assert result.status_code == 201, result.text
    return str(result.json()["id"])


def save_paper(env: Env, sid: str, file_id: str) -> Record:
    return call(
        env,
        "student1",
        "save_draft",
        submission_id=sid,
        expected_version=0,
        file_ids=[file_id],
        file_roles={file_id: "acceptance_proof"},
        form={
            "title": "合成论文",
            "contribution": "实验设计",
            "publication_status": "accepted",
            "acceptance_date": "2026-10-20",
        },
    )


def approve(env: Env, sid: str, receipt: Record) -> Record:
    call(
        env,
        "teacher",
        "record_review_decision",
        submission_id=sid,
        version_id=receipt["version_id"],
        expected_version=receipt["lock_version"],
        outcome="approved",
        opinion="材料完整",
    )
    assert drain(env[0].state.sessions) >= 1
    return call(env, "student1", "get_submission", submission_id=sid)


def revoke(env: Env) -> None:
    sessions: sessionmaker[Session] = env[0].state.sessions
    with sessions.begin() as session:
        relation = session.scalar(
            select(Supervision).where(
                Supervision.student_id == env[2]["student1"],
                Supervision.teacher_id == env[2]["teacher"],
            )
        )
        assert relation
        relation.valid_to = datetime.now(UTC).isoformat()


def make_task(env: Env, rule_id: str, *, overdue: bool = False) -> str:
    deadline = datetime.now(UTC) + timedelta(days=-2 if overdue else 30)
    result = call(
        env,
        "manager",
        "create_cultivation_task",
        title="合成评审任务",
        period="2026",
        rule_id=rule_id,
        deadline=deadline.isoformat(),
        reviewer_id=env[2]["teacher"],
        student_ids=[env[2]["student1"]],
    )
    return str(result["id"])


def test_catalog_limits_roles_and_describes_business_arguments() -> None:
    assert len(TOOLS) == len(CATALOG)
    for item in TOOLS:
        assert item.roles and item.roles <= ALL
        assert item.schema["additionalProperties"] is False
        assert item.schema["type"] == "object"
        assert not item.confirm or item.write
        fields = cast(Record, item.schema["properties"])
        assert not fields.keys() & {
            "idempotency_key",
            "session",
            "sql",
            "url",
            "path",
            "user_id",
        }
    assert CATALOG["create_cultivation_task"].roles == MANAGER
    assert CATALOG["submit_for_review"].roles == STUDENT
    assert CATALOG["record_review_decision"].roles == STAFF
    assert CATALOG["list_review_operations"].roles == {"operator"}
    assert CATALOG["publish_assessment_results"].roles == {"teacher"}
    for name in (
        "submit_for_review",
        "open_progress_update",
        "assign_reviewer",
        "record_review_decision",
        "resolve_correction",
        "publish_rule",
        "create_cultivation_task",
        "confirm_assessment",
        "confirm_assessment_batch",
        "publish_assessment_results",
        "resolve_appeal",
        "create_export",
    ):
        assert CATALOG[name].confirm
    assert CATALOG["save_draft"].write and not CATALOG["save_draft"].confirm
    assert "expected_version" in cast(
        Record, CATALOG["save_draft"].schema["properties"]
    )


def test_workspace_gateway_draft_replay_and_confirmation(app_env: Env) -> None:
    student = app_env[1]["student1"]
    path = "/api/v1/workspace/mcp"

    def invoke(name: str, **args: object) -> Record:
        response = student.post(path, json={"name": name, "arguments": args})
        assert response.is_success, response.text
        return response.json()

    created = invoke(
        "create_draft",
        kind="paper",
        reviewer_id=app_env[2]["teacher"],
        idempotency_key="business-create-1",
    )
    sid = str(created["id"])
    fid = upload(app_env, sid)
    args: Record = {
        "submission_id": sid,
        "expected_version": 0,
        "file_ids": [fid],
        "form": {
            "title": "论文初稿",
            "contribution": "构建数据集",
            "publication_status": "accepted",
            "acceptance_date": "2026-12-01",
        },
        "idempotency_key": "business-save-1",
    }
    saved = invoke("save_draft", **args)
    assert saved == invoke("save_draft", **args)
    assert saved["lock_version"] == 1
    saved = invoke(
        "save_draft",
        submission_id=sid,
        expected_version=1,
        form=args["form"],
        idempotency_key="business-save-2",
    )
    draft = cast(Record, invoke("get_submission", submission_id=sid)["draft"])
    assert draft["file_ids"] == [fid]
    confirmation = invoke(
        "submit_for_review",
        submission_id=sid,
        expected_version=saved["lock_version"],
        idempotency_key="business-submit-1",
    )
    assert confirmation["status"] == "confirmation_required"
    assert confirmation["confirmation_id"] and confirmation["confirmation_url"]
    assert invoke("get_submission", submission_id=sid)["versions"] == []


def test_workspace_doi_rejects_arbitrary_urls(app_env: Env) -> None:
    response = app_env[1]["student1"].post(
        "/api/v1/workspace/mcp",
        json={
            "name": "lookup_doi",
            "arguments": {"doi": "https://example.org/10.1000/abc"},
        },
    )
    assert response.status_code == 422 and "DOI" in response.text


def test_submission_scopes_and_reviewer_revocation(app_env: Env) -> None:
    sid, fid = create_paper(app_env)
    _, foreign = create_paper(app_env, "student2")
    with pytest.raises(ValidationError):
        call(
            app_env,
            "student1",
            "save_draft",
            submission_id=sid,
            form={},
            expected_version=True,
        )
    with pytest.raises(ValidationError):
        call(app_env, "student1", "get_submission", submission_id=sid, user_id="other")
    with pytest.raises(HTTPException) as rejected:
        save_paper(app_env, sid, foreign)
    assert rejected.value.status_code == 422
    with pytest.raises(HTTPException) as invisible:
        call(app_env, "teacher", "get_submission", submission_id=sid)
    assert invisible.value.status_code == 404
    assert save_paper(app_env, sid, fid)["lock_version"] == 1
    with pytest.raises(HTTPException) as stale:
        save_paper(app_env, sid, fid)
    assert stale.value.status_code == 409
    with pytest.raises(HTTPException) as stale_submit:
        call(
            app_env,
            "student1",
            "submit_for_review",
            submission_id=sid,
            expected_version=0,
        )
    assert stale_submit.value.status_code == 409
    revoke(app_env)
    with pytest.raises(HTTPException) as revoked:
        call(
            app_env,
            "student1",
            "submit_for_review",
            submission_id=sid,
            expected_version=1,
        )
    assert revoked.value.status_code == 422
    detail = call(app_env, "student1", "get_submission", submission_id=sid)
    assert detail["versions"] == [] and detail["ai_jobs"] == []


def test_reassignment_and_review_job_scope(app_env: Env) -> None:
    sid, fid = create_paper(app_env)
    save_paper(app_env, sid, fid)
    receipt = call(
        app_env, "student1", "submit_for_review", submission_id=sid, expected_version=1
    )
    with pytest.raises(HTTPException) as invalid:
        call(
            app_env,
            "manager",
            "assign_reviewer",
            submission_id=sid,
            expected_version=receipt["lock_version"],
            reviewer_id=app_env[2]["student2"],
            reason="调整复核人",
        )
    assert invalid.value.status_code == 422
    job = call(
        app_env,
        "teacher",
        "start_review_job",
        submission_id=sid,
        version_id=receipt["version_id"],
    )
    with pytest.raises(HTTPException) as denied:
        call(app_env, "student2", "get_review_job", job_id=job["id"])
    assert denied.value.status_code == 404
    cancelled = call(app_env, "teacher", "cancel_review_job", job_id=job["id"])
    assert cancelled["status"] == "cancelled"


def test_paper_review_history_notification_and_export(app_env: Env) -> None:
    sid, fid = create_paper(app_env)
    save_paper(app_env, sid, fid)
    materials = call(app_env, "student1", "check_materials", submission_id=sid)
    assert materials["form_error"] is None and rows(materials)[0]["available"]
    receipt = call(
        app_env, "student1", "submit_for_review", submission_id=sid, expected_version=1
    )
    assert receipt["number"] == 1
    with pytest.raises(HTTPException) as repeated:
        call(
            app_env,
            "student1",
            "submit_for_review",
            submission_id=sid,
            expected_version=1,
        )
    assert repeated.value.status_code == 409
    sessions: sessionmaker[Session] = app_env[0].state.sessions
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Version)) == 1
        assert session.scalar(select(func.count()).select_from(AIJob)) == 1
    assert (
        call(app_env, "teacher", "get_event", event_id=receipt["event_id"])["status"]
        == "pending"
    )
    job = call(app_env, "teacher", "get_review_job", job_id=receipt["ai_job_id"])
    assert job["version_id"] == receipt["version_id"]
    assert (
        rows(call(app_env, "teacher", "list_review_queue"))[0]["submission_id"] == sid
    )
    teacher_view = rows(call(app_env, "teacher", "list_submissions", limit=1))[0]
    assert teacher_view["draft"] is None
    assert not rows(call(app_env, "student2", "list_submissions"))
    original = approve(app_env, sid, receipt)
    archive = call(app_env, "teacher", "get_archive", submission_id=sid)
    assert archive["effective"] and archive["version_id"] == receipt["version_id"]
    notification = rows(call(app_env, "student1", "list_notifications"))[0]
    with pytest.raises(HTTPException) as denied:
        call(
            app_env,
            "student2",
            "mark_notification_read",
            notification_id=notification["id"],
        )
    assert denied.value.status_code == 404
    call(
        app_env,
        "student1",
        "mark_notification_read",
        notification_id=notification["id"],
    )
    assert rows(call(app_env, "student1", "list_notifications"))[0]["read"]
    opened = call(
        app_env,
        "student1",
        "open_progress_update",
        submission_id=sid,
        expected_version=original["lock_version"],
        reason="论文正式刊载",
    )
    assert opened["status"] == "returned"
    proof = upload(app_env, sid)
    with pytest.raises(HTTPException) as not_submitted:
        call(app_env, "teacher", "check_materials", submission_id=sid, file_ids=[proof])
    assert not_submitted.value.status_code == 404
    updated = call(
        app_env,
        "student1",
        "save_draft",
        submission_id=sid,
        expected_version=opened["lock_version"],
        form={
            "title": "合成论文",
            "contribution": "实验设计",
            "publication_status": "published",
            "publication_date": "2026-11-30",
        },
    )
    draft = cast(
        Record, call(app_env, "student1", "get_submission", submission_id=sid)["draft"]
    )
    assert draft["file_ids"] == [fid] and draft["file_roles"] == {
        fid: "acceptance_proof"
    }
    updated = call(
        app_env,
        "student1",
        "save_draft",
        submission_id=sid,
        expected_version=updated["lock_version"],
        form=draft["form"],
        file_ids=[fid, proof],
        file_roles={fid: "acceptance_proof", proof: "publication_proof"},
    )
    second = call(
        app_env,
        "student1",
        "submit_for_review",
        submission_id=sid,
        expected_version=updated["lock_version"],
    )
    current = approve(app_env, sid, second)
    assert current["effective_archive_id"] != archive["id"]
    old = call(
        app_env, "student1", "get_archive", submission_id=sid, archive_id=archive["id"]
    )
    assert not old["effective"] and old["number"] == 1
    exported = call(app_env, "teacher", "create_export", submission_ids=[sid])
    assert process_exports(sessions) == 1
    export_id = exported["id"]
    assert (
        call(app_env, "teacher", "get_export", export_id=export_id)["status"]
        == "succeeded"
    )
    download = call(app_env, "teacher", "request_export_download", export_id=export_id)
    result = app_env[1]["teacher"].get(str(download["download_url"]))
    assert (
        result.status_code == 200
        and result.json()["records"][0]["version_id"] == second["version_id"]
    )
    correction = call(
        app_env,
        "student1",
        "request_correction",
        submission_id=sid,
        reason="更正作者信息",
        expected_version=current["lock_version"],
    )
    resolved = call(
        app_env,
        "manager",
        "resolve_correction",
        correction_id=correction["id"],
        expected_version=correction["lock_version"],
        outcome="approve",
        opinion="请补充证明",
    )
    assert resolved["status"] == "opened"
    revoke(app_env)
    with pytest.raises(HTTPException) as revoked:
        call(app_env, "teacher", "request_export_download", export_id=export_id)
    assert revoked.value.status_code == 404
    assert app_env[1]["teacher"].get(str(download["download_url"])).status_code == 404
    assert not rows(call(app_env, "teacher", "list_submissions"))


def test_task_scope_growth_warning_and_workbench(app_env: Env) -> None:
    _, _, ids = app_env
    people = rows(call(app_env, "student1", "list_people"))
    assert {person["id"] for person in people} == {
        ids["student1"],
        ids["teacher"],
        ids["manager"],
    }
    rule = call(
        app_env,
        "manager",
        "publish_rule",
        title="阶段总结",
        content="分项总结",
        required_fields=["summary", "plan"],
    )
    assert rule["id"] in {r["id"] for r in rows(call(app_env, "manager", "list_rules"))}
    task_id = make_task(app_env, str(rule["id"]), overdue=True)
    assert not rows(call(app_env, "student2", "list_my_tasks"))
    task = rows(call(app_env, "student1", "list_my_tasks"))[0]
    assert task["id"] == task_id and task["student_ids"] == [ids["student1"]]
    with pytest.raises(HTTPException) as ineligible:
        call(app_env, "student2", "create_draft", kind="annual", task_id=task_id)
    assert ineligible.value.status_code == 404
    created = call(app_env, "student1", "create_draft", kind="annual", task_id=task_id)
    references = call(
        app_env, "student1", "list_reference_options", submission_id=created["id"]
    )
    assert references["eligible"] == []
    summary = call(app_env, "teacher", "get_workbench_summary")
    assert summary["task_count"] == 1 and rows(summary, "tasks")[0]["id"] == task_id
    alert = call(
        app_env,
        "teacher",
        "send_reminder",
        student_id=ids["student1"],
        task_id=task_id,
        title="补交",
        text="请完成总结",
    )
    assert rows(call(app_env, "student1", "list_alerts"))[0]["id"] == alert["id"]
    call(
        app_env,
        "student1",
        "follow_alert",
        alert_id=alert["id"],
        expected_version=0,
        status="done",
        note="收到",
    )
    warning = rows(call(app_env, "teacher", "list_warnings"))[0]
    action = {
        "warning_id": warning["id"],
        "expected_revision": warning["revision"],
        "status": "tracking",
        "note": "已沟通",
    }
    call(app_env, "teacher", "record_warning_action", **action)
    with pytest.raises(HTTPException) as stale:
        call(app_env, "teacher", "record_warning_action", **action)
    assert stale.value.status_code == 409
    entry = call(
        app_env,
        "student1",
        "create_growth_entry",
        student_id=ids["student1"],
        kind="goal",
        title="年度计划",
        body="准备材料",
        period="2026",
    )
    call(
        app_env,
        "student1",
        "revise_growth_plan",
        entry_id=entry["id"],
        title="新计划",
        body="补充材料",
        expected_version=0,
    )
    call(
        app_env,
        "student1",
        "complete_growth_entry",
        entry_id=entry["id"],
        expected_version=1,
        status="done",
    )
    report = call(app_env, "teacher", "list_growth_entries", student_id=ids["student1"])
    assert rows(report, "entries")[0]["status"] == "done"
    overview = call(app_env, "manager", "get_growth_overview", limit=1)
    assert len(rows(overview)) == 1 and overview["next_offset"] == 1
    assert (
        call(app_env, "teacher", "get_portrait_guidance", student_id=ids["student1"])[
            "student_id"
        ]
        == ids["student1"]
    )
    logs = rows(call(app_env, "manager", "list_audit_logs"))
    assert {"task.published", "rule.published"} <= {row["action"] for row in logs}
    assert call(app_env, "manager", "get_workspace_status")["storage"] == "server"
    assert rows(call(app_env, "operator", "list_review_operations")) == []


def test_annual_supplement_and_dispute(
    env: Env, annual: tuple[FastAPI, dict[str, Client], str, str, Record, Record]
) -> None:
    app, _, url, fid, _, version = annual
    sid = url.rsplit("/", 1)[1]
    issue = {
        "submission_id": sid,
        "issue_id": "submission_date",
        "version_id": version["version_id"],
    }
    processor = cast(Callable[[Record, Record, Path, bool], Record], delivery.processor)

    def missing(pack: Record, config: Record, root: Path) -> Record:
        return processor(pack, config, root, True)

    run_ai = cast(
        Callable[
            [sessionmaker[Session], Path, Callable[[Record, Record, Path], Record]],
            bool,
        ],
        worker.run_ai,
    )
    assert run_ai(app.state.sessions, app.state.file_root, missing)
    detail = call(env, "student1", "get_submission", submission_id=sid)
    followup = call(
        env,
        "student1",
        "supplement_annual_review",
        **issue,
        expected_version=detail["lock_version"],
        file_id=fid,
        page_number=1,
        note="请核对首页日期",
    )
    assert followup["status"] == "queued"
    assert run_ai(app.state.sessions, app.state.file_root, missing)
    detail = call(env, "student1", "get_submission", submission_id=sid)
    dispute = call(
        env,
        "student1",
        "appeal_annual_review",
        **issue,
        expected_version=detail["lock_version"],
        note="申请教师逐项复核",
    )
    assert dispute["state"] == "disputed"
    decision = call(
        env,
        "teacher",
        "decide_annual_review",
        **issue,
        expected_version=dispute["lock_version"],
        outcome="returned",
        opinion="请补正日期",
    )
    assert decision["status"] == "returned"


def test_batch_assessment_rejects_stale_items_atomically(app_env: Env) -> None:
    url, _, _ = applications(app_env)
    task_id = url.rsplit("/", 1)[1]
    report = call(app_env, "teacher", "list_assessment_results", task_id=task_id)
    first, second = [batch_item(row) for row in rows(report, "rows")]
    first["expected_version"] = first.pop("expected_lock_version")
    with pytest.raises(HTTPException) as stale:
        call(
            app_env,
            "teacher",
            "confirm_assessment_batch",
            task_id=task_id,
            items=[first, {**second, "suggestion_id": "stale"}],
            note="逐项复核",
        )
    assert stale.value.status_code == 409
    confirmed = call(
        app_env,
        "teacher",
        "confirm_assessment_batch",
        task_id=task_id,
        items=[first, second],
        note="逐项复核",
    )
    assert confirmed["confirmed_count"] == 2
    review_deadline = datetime(2100, 1, 20, tzinfo=UTC)
    adjusted = call(
        app_env,
        "manager",
        "set_review_deadline",
        task_id=task_id,
        review_deadline=review_deadline.isoformat(),
    )
    assert adjusted["review_deadline"] == review_deadline.isoformat()
    correction = call(
        app_env,
        "student1",
        "correct_assessment",
        submission_id=first["submission_id"],
        version_id=first["version_id"],
        expected_version=rows(confirmed)[0]["lock_version"],
    )
    assert correction["status"] == "returned"


def test_assessment_appeal_and_publication_snapshot(app_env: Env) -> None:
    task_id = make_task(app_env, "scholarship-1")
    assert call(app_env, "student1", "get_assessment_schema")["scholarship_fields"]
    sid = str(
        call(app_env, "student1", "create_draft", kind="scholarship", task_id=task_id)[
            "id"
        ]
    )
    fid = upload(app_env, sid)
    saved = call(
        app_env,
        "student1",
        "save_draft",
        submission_id=sid,
        expected_version=0,
        form={"title": "合成奖学金申报", "summary": "合成材料"},
        file_ids=[fid],
    )
    submitted = call(
        app_env,
        "student1",
        "submit_for_review",
        submission_id=sid,
        expected_version=saved["lock_version"],
    )
    version = submitted["version_id"]
    assert call(app_env, "teacher", "get_assessment", submission_id=sid)["can_review"]
    scores = dict.fromkeys(SCORE_FIELDS, 0)
    call(
        app_env,
        "teacher",
        "confirm_assessment",
        submission_id=sid,
        version_id=version,
        expected_version=submitted["lock_version"],
        outcome="approved",
        scores=scores,
        note="已核实原件",
    )
    drain(app_env[0].state.sessions)
    results = call(app_env, "teacher", "list_assessment_results", task_id=task_id)
    assert results["can_publish"] and rows(results, "rows")[0]["total"] == 0
    current = call(app_env, "student1", "get_submission", submission_id=sid)
    call(
        app_env,
        "student1",
        "create_appeal",
        submission_id=sid,
        version_id=version,
        expected_version=current["lock_version"],
        reason="请复核论文分数",
    )
    appeals = call(app_env, "teacher", "list_appeals", submission_id=sid)
    assert appeals["can_resolve"]
    current = call(app_env, "teacher", "get_submission", submission_id=sid)
    call(
        app_env,
        "teacher",
        "resolve_appeal",
        submission_id=sid,
        version_id=version,
        expected_version=current["lock_version"],
        appeal_id=rows(appeals, "appeals")[0]["id"],
        scores={**scores, "papers": 4},
        note="已核对论文证明材料",
    )
    with pytest.raises(HTTPException) as stale:
        call(
            app_env,
            "teacher",
            "publish_assessment_results",
            task_id=task_id,
            publication_snapshot=results["publication_snapshot"],
        )
    assert stale.value.status_code == 409
    updated = call(app_env, "teacher", "list_assessment_results", task_id=task_id)
    assert rows(updated, "rows")[0]["total"] == 4
    published = call(
        app_env,
        "teacher",
        "publish_assessment_results",
        task_id=task_id,
        publication_snapshot=updated["publication_snapshot"],
    )
    assert published["publication_status"] == "published"
    csv = call(app_env, "manager", "request_assessment_export", task_id=task_id)
    assert str(version) in app_env[1]["manager"].get(str(csv["download_url"])).text
