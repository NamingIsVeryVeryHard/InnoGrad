"""Transactional submission writes shared by HTTP and the worker."""

import hashlib
import json
import os

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from ..access import can_read, relation
from ..model_client.requests import job_config
from ..assessments.rules import ASSESSMENT_KINDS, final_result
from ..db import (
    AIJob,
    Archive,
    AssessmentReview,
    Audit,
    Correction,
    Decision,
    File,
    Outbox,
    ReviewChange,
    Submission,
    Task,
    User,
    Version,
    now,
    uid,
)
from .forms import (
    ACHIEVEMENT_KINDS,
    default_requirements_for_kind,
    normalize_file_roles,
    validate_submission_form,
)
from .queries import latest_review_job, latest_suggestion


class CommandError(Exception):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _update_submission(session, sub, expected, *conditions, **values):
    if sub.lock_version != expected:
        return False
    result = session.execute(
        update(Submission)
        .where(
            Submission.id == sub.id, Submission.lock_version == expected, *conditions
        )
        .values(lock_version=expected + 1, **values)
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount == 1


def cas(session, sub, expected, **values):
    if not _update_submission(session, sub, expected, **values):
        raise CommandError(409, "版本已变化，请刷新后重试")


def _files_by_id(session, ids):
    if not ids:
        return {}
    return {
        row.id: row for row in session.scalars(select(File).where(File.id.in_(ids)))
    }


def _review_job(sub, version, actor_id, files, *, on_submit=False):
    pack = {
        "version_id": version.id,
        "snapshot": version.snapshot,
        "files": [
            {
                "id": row.id,
                "name": row.name,
                "storage_key": row.storage_key,
                "sha256": row.sha256,
                "media_type": row.media_type,
            }
            for row in files
        ],
    }
    error = None
    try:
        config = job_config(ordinary=sub.kind not in ASSESSMENT_KINDS)
    except ValueError as exc:
        if not on_submit:
            raise CommandError(422, "AI 服务配置不完整，请联系管理员") from exc
        config = {"mode": "disabled", "workflow": version.snapshot["review_workflow"]}
        error = "Agent 服务待配置或配置无效；材料已保存，配置完成后可重新启动审核"
    return AIJob(
        id=uid(),
        submission_id=sub.id,
        version_id=version.id,
        requested_by=actor_id,
        input_pack=pack,
        input_hash=hashlib.sha256(
            json.dumps(pack, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest(),
        config=config,
        status="failed" if error else "queued",
        error=error,
    )


def _visible_submission(session, actor, submission_id, *, owner=False):
    current_actor = session.get(User, actor.id, populate_existing=True)
    sub = session.get(Submission, submission_id, populate_existing=True)
    if not can_read(session, current_actor, sub) or (
        owner and sub.student_id != actor.id
    ):
        raise CommandError(404, "记录不存在或无权访问")
    return sub, current_actor


def submit(session, actor, submission_id, expected_lock, root):
    sub, actor = _visible_submission(session, actor, submission_id, owner=True)
    actor_id = actor.id
    if sub.status not in ("draft", "returned"):
        raise CommandError(409, "当前状态不能提交")
    draft = sub.draft
    task = session.get(Task, sub.task_id) if sub.task_id else None
    ids = list(dict.fromkeys(draft.get("file_ids", [])))
    try:
        form = validate_submission_form(
            sub.kind,
            draft.get("form", {}),
            ids,
            task.requirements if task else None,
        )
    except (ValueError, TypeError) as exc:
        raise CommandError(422, str(exc)) from exc
    files = _files_by_id(session, ids)
    for fid in ids:
        row = files.get(fid)
        if (
            not row
            or row.submission_id != sub.id
            or row.owner_id != actor_id
            or row.status != "ready"
            or not (root / row.storage_key).exists()
        ):
            raise CommandError(422, "附件不可用或无权引用")

    refs = []
    for ref_id in dict.fromkeys(draft.get("reference_ids", [])):
        ref = session.get(Submission, ref_id)
        if not ref or ref.student_id != actor_id:
            raise CommandError(404, "记录不存在或无权访问")
        if ref.kind not in ACHIEVEMENT_KINDS or not ref.current_version_id:
            raise CommandError(422, "只能引用本人已提交的成果")
        version_id = ref.current_version_id
        if ref.effective_archive_id:
            version_id = session.get(Archive, ref.effective_archive_id).version_id
        version = session.get(Version, version_id)
        refs.append(
            {
                "submission_id": ref.id,
                "kind": ref.kind,
                "version_id": version.id,
                "recognition": "archived" if ref.effective_archive_id else "unverified",
                "form": version.snapshot["form"],
            }
        )

    correction_id = session.scalar(
        select(Correction.id).where(
            Correction.submission_id == sub.id,
            Correction.status == "opened",
        )
    )
    number = (
        session.scalar(
            select(func.max(Version.number)).where(Version.submission_id == sub.id)
        )
        or 0
    ) + 1
    version = Version(
        id=uid(),
        submission_id=sub.id,
        number=number,
        snapshot={
            "review_workflow": os.getenv("REVIEW_WORKFLOW", "manual"),
            "correction_id": correction_id,
            "form": form,
            "file_ids": ids,
            "file_roles": normalize_file_roles(
                ids, draft.get("file_roles"), kind=sub.kind
            ),
            "references": refs,
            "requirements": task.requirements
            if task
            else default_requirements_for_kind(sub.kind),
            "period": task.period if task else form.get("period") or None,
            "late": bool(task and now() > task.deadline),
        },
    )
    cas(
        session,
        sub,
        expected_lock,
        current_version_id=version.id,
        status="pending_review",
    )
    session.add(version)
    session.flush()
    job = _review_job(
        sub, version, actor_id, [files[fid] for fid in ids], on_submit=True
    )
    event = Outbox(
        id=uid(),
        kind="submission.version_created",
        aggregate_id=sub.id,
        payload={"version_id": version.id, "ai_job_id": job.id},
    )
    session.add_all(
        [
            job,
            event,
            Audit(actor_id=actor_id, action="version.submitted", object_id=version.id),
        ]
    )
    return {
        "version_id": version.id,
        "number": number,
        "status": sub.status,
        "lock_version": sub.lock_version,
        "event_id": event.id,
        "ai_job_id": job.id,
    }


def rerun_review(session, actor, submission_id, version_id):
    sub, actor = _visible_submission(session, actor, submission_id)
    actor_id = actor.id
    version = session.get(Version, version_id)
    if not version or version.submission_id != sub.id:
        raise CommandError(404, "提交版本不存在")
    if sub.kind in ASSESSMENT_KINDS:
        active = session.scalar(
            latest_review_job(sub.id, version.id).where(
                AIJob.status.in_(("queued", "running"))
            )
        )
        if active:
            return {"id": active.id, "status": active.status}
    ids = version.snapshot["file_ids"]
    files = _files_by_id(session, ids)
    job = _review_job(sub, version, actor_id, [files[fid] for fid in ids])
    cas(session, sub, sub.lock_version)
    session.add_all(
        [job, Audit(actor_id=actor_id, action="ai.requested", object_id=job.id)]
    )
    return {"id": job.id, "status": "queued"}


def reviewer_submission(session, actor, submission_id):
    sub, actor = _visible_submission(session, actor, submission_id)
    if sub.kind in ASSESSMENT_KINDS:
        raise CommandError(409, "请在奖学金/中期考核页面完成分项评分并提交评审结论")
    if not (
        actor.role == "teacher"
        and sub.reviewer_id == actor.id
        or actor.role == "manager"
        and os.getenv("REVIEW_WORKFLOW") == "agent"
    ):
        raise CommandError(403, "没有本次复核权限")
    return sub


def assessment_reviewer(session, actor, submission_id):
    sub, actor = _visible_submission(session, actor, submission_id)
    if sub.kind not in ASSESSMENT_KINDS:
        raise CommandError(422, "材料类别不支持此评审")
    if actor.role != "teacher" or sub.reviewer_id != actor.id:
        raise CommandError(403, "只有任务指定且仍有指导权限的复核教师可核定评分")
    return sub


def confirm_assessment(session, actor, submission_id, body):
    sub = assessment_reviewer(session, actor, submission_id)
    if sub.current_version_id != body.version_id or sub.status != "pending_review":
        raise CommandError(409, "版本已变化或已处理，请刷新")
    version = session.get(Version, body.version_id)
    result = {}
    conclusion = "returned"
    if body.outcome == "approved":
        try:
            result = final_result(sub.kind, body, version.snapshot["requirements"])
        except ValueError as exc:
            raise CommandError(422, str(exc)) from exc
        if sub.kind == "scholarship":
            conclusion = "scored"
        else:
            conclusion = "passed" if result["total"] >= 60 else "failed"
    result["original_suggestion"], _ = latest_suggestion(session, sub, version)
    decision = _record_decision(
        session,
        sub,
        body.expected_lock_version,
        version.id,
        body.outcome,
        f"[{conclusion}] {body.note}",
        actor_id=actor.id,
        audit_action="assessment." + conclusion,
    )
    if decision is None:
        raise CommandError(409, "版本已变化，请刷新后重试")
    review = AssessmentReview(
        id=uid(),
        version_id=version.id,
        reviewer_id=actor.id,
        conclusion=conclusion,
        result=result,
        note=body.note,
    )
    session.add(review)
    return {
        "id": review.id,
        "conclusion": conclusion,
        "result": result,
        "lock_version": sub.lock_version,
    }


def decide(session, actor, submission_id, expected_lock, version_id, outcome, opinion):
    sub = reviewer_submission(session, actor, submission_id)
    if outcome not in ("approved", "returned"):
        raise CommandError(422, "复核结论无效")
    if sub.status != "pending_review" or sub.current_version_id != version_id:
        raise CommandError(409, "该版本不再等待复核")
    if os.getenv("REVIEW_WORKFLOW", "manual") == "agent":
        from .review import assess

        latest = session.scalar(latest_review_job(sub.id, version_id))
        if not latest or assess(latest)[0] != "exception":
            raise CommandError(
                409, "只有 Agent 发现异常、无法判断或执行失败的任务需要机构处理"
            )
    decision = _record_decision(
        session,
        sub,
        expected_lock,
        version_id,
        outcome,
        opinion,
        actor_id=actor.id,
    )
    if decision is None:
        raise CommandError(409, "版本已变化，请刷新后重试")
    return {"id": decision.id, "status": sub.status, "lock_version": sub.lock_version}


def _agent_identity(session):
    agent = session.scalar(select(User).where(User.username == "__innograd_agent__"))
    if agent is None:
        try:
            with session.begin_nested():
                agent = User(
                    id=uid(),
                    username="__innograd_agent__",
                    name="InnoGrad 审核 Agent",
                    role="service",
                    enabled=0,
                    password_hash="disabled$disabled",
                )
                session.add(agent)
        except IntegrityError:
            agent = session.scalar(
                select(User).where(User.username == "__innograd_agent__")
            )
            if agent is None:
                raise
    if agent.role != "service" or agent.enabled:
        raise ValueError("Invalid Agent service identity")
    return agent.id


def _record_decision(
    session,
    sub,
    expected_lock,
    version_id,
    outcome,
    opinion,
    *,
    actor_id=None,
    job_id=None,
    audit_action=None,
):
    if not _update_submission(
        session,
        sub,
        expected_lock,
        Submission.current_version_id == version_id,
        Submission.status == "pending_review",
        status=outcome,
    ):
        return None
    if job_id is not None:
        actor_id = _agent_identity(session)
    decision = Decision(
        id=uid(),
        version_id=version_id,
        reviewer_id=actor_id,
        outcome=outcome,
        opinion=opinion,
        actor_type="agent" if job_id is not None else "human",
        ai_job_id=job_id,
    )
    session.add(decision)
    if outcome == "approved":
        payload = {"version_id": version_id, "decision_id": decision.id}
        if job_id is not None:
            payload["ai_job_id"] = job_id
        session.add(
            Outbox(kind="review.approved", aggregate_id=sub.id, payload=payload)
        )
    action = "agent.review_approved" if job_id is not None else f"review.{outcome}"
    session.add(
        Audit(actor_id=actor_id, action=audit_action or action, object_id=version_id)
    )
    return decision


def apply_auto_decision(session, job):
    from .review import assess

    if job.config.get("workflow") != "agent":
        return
    sub = session.get(Submission, job.submission_id)
    if (
        not sub
        or sub.kind in ASSESSMENT_KINDS
        or sub.current_version_id != job.version_id
        or sub.status != "pending_review"
    ):
        return
    latest = session.scalar(
        latest_review_job(sub.id, job.version_id).with_only_columns(AIJob.id)
    )
    if latest != job.id:
        return
    outcome, reason = assess(job)
    job.result = {**(job.result or {}), "routing": {"state": outcome, "reason": reason}}
    if outcome != "passed":
        return
    student = session.get(User, sub.student_id)
    reviewer = session.get(User, sub.reviewer_id)
    if (
        not student
        or not student.enabled
        or not reviewer
        or not reviewer.enabled
        or not relation(session, sub.reviewer_id, sub.student_id)
    ):
        job.result = {
            **job.result,
            "routing": {
                "state": "exception",
                "reason": "账号或指导授权已变化，需机构核验",
            },
        }
        return
    _record_decision(
        session,
        sub,
        sub.lock_version,
        job.version_id,
        "approved",
        "Agent 审核通过：材料检查完整，证据可追溯。报告 " + job.id,
        job_id=job.id,
    )


def _active_correction(session, submission_id):
    return session.scalar(
        select(Correction.id).where(
            Correction.submission_id == submission_id,
            Correction.status.in_(("pending", "opened")),
        )
    )


def correction_request_submission(session, actor, submission_id):
    sub, actor = _visible_submission(session, actor, submission_id)
    if actor.role not in ("student", "teacher", "manager"):
        raise CommandError(403, "没有更正申请权限")
    return sub


def request_correction(session, actor, submission_id, expected_lock, reason):
    sub = correction_request_submission(session, actor, submission_id)
    actor_id = actor.id
    if sub.status != "archived" or not sub.effective_archive_id:
        raise CommandError(409, "仅已归档记录可申请更正")
    if _active_correction(session, sub.id):
        raise CommandError(409, "已有待处理或进行中的更正")
    cas(session, sub, expected_lock)
    row = Correction(
        id=uid(),
        submission_id=sub.id,
        archive_id=sub.effective_archive_id,
        requested_by=actor_id,
        reason=reason,
    )
    session.add_all(
        [
            row,
            Audit(actor_id=actor_id, action="correction.requested", object_id=row.id),
        ]
    )
    return {"id": row.id, "status": "pending", "lock_version": sub.lock_version}


def _archive_draft(session, archive_id, *, keep_references):
    archive = session.get(Archive, archive_id)
    snapshot = session.get(Version, archive.version_id).snapshot
    return {
        "form": snapshot["form"],
        "file_ids": snapshot["file_ids"],
        "file_roles": snapshot.get("file_roles", {}),
        "reference_ids": [
            item["submission_id"] for item in snapshot.get("references", [])
        ]
        if keep_references
        else [],
    }


def managed_correction(session, actor, correction_id):
    row = session.get(Correction, correction_id, populate_existing=True)
    if row is None:
        raise CommandError(404, "更正申请不存在")
    sub, actor = _visible_submission(session, actor, row.submission_id)
    if actor.role != "manager":
        raise CommandError(403, "只有范围内管理教师可处理更正")
    return sub, row


def handle_correction(session, actor, correction_id, expected_lock, outcome, opinion):
    sub, row = managed_correction(session, actor, correction_id)
    if outcome not in ("approve", "reject"):
        raise CommandError(422, "更正处理结论无效")
    actor_id = actor.id
    if (
        row.status != "pending"
        or sub.status != "archived"
        or sub.effective_archive_id != row.archive_id
    ):
        raise CommandError(409, "更正或档案状态已变化")
    if outcome == "approve":
        draft = _archive_draft(session, row.archive_id, keep_references=True)
        cas(session, sub, expected_lock, status="returned", draft=draft)
        row.status = "opened"
    else:
        cas(session, sub, expected_lock)
        row.status = "rejected"
    row.handled_by, row.opinion = actor_id, opinion
    session.add(
        Audit(actor_id=actor_id, action=f"correction.{row.status}", object_id=row.id)
    )
    return {"status": row.status, "lock_version": sub.lock_version}


def open_progress_update(session, actor, submission_id, expected_lock, reason):
    sub, actor = _visible_submission(session, actor, submission_id, owner=True)
    actor_id = actor.id
    if sub.kind not in ACHIEVEMENT_KINDS or sub.status != "archived":
        raise CommandError(409, "仅已归档成果可发起正常进展更新")
    if _active_correction(session, sub.id):
        raise CommandError(409, "请先处理进行中的更正")
    draft = _archive_draft(session, sub.effective_archive_id, keep_references=False)
    cas(session, sub, expected_lock, status="returned", draft=draft)
    session.add_all(
        [
            ReviewChange(
                submission_id=sub.id,
                reviewer_id=sub.reviewer_id,
                actor_id=actor_id,
                reason="进展更新：" + reason,
            ),
            Audit(
                actor_id=actor_id, action=f"{sub.kind}.update_opened", object_id=sub.id
            ),
        ]
    )
    return {"status": sub.status, "lock_version": sub.lock_version}


def archive_approved(session, event):
    from ..growth.portraits import ensure_snapshot

    decision = session.get(Decision, event.payload["decision_id"])
    version = session.get(Version, event.payload["version_id"])
    if (
        not decision
        or decision.outcome != "approved"
        or not version
        or decision.version_id != version.id
        or version.submission_id != event.aggregate_id
    ):
        raise ValueError("Invalid archive event")
    sub = session.get(Submission, event.aggregate_id)
    archive = session.scalar(select(Archive).where(Archive.version_id == version.id))
    if not archive:
        archive = Archive(id=uid(), version_id=version.id, decision_id=decision.id)
        session.add(archive)
        session.flush()
    changed = session.execute(
        update(Submission)
        .where(
            Submission.id == sub.id,
            Submission.current_version_id == version.id,
            Submission.status == "approved",
        )
        .values(
            status="archived",
            effective_archive_id=archive.id,
            lock_version=Submission.lock_version + 1,
        )
    )
    correction_id = version.snapshot.get("correction_id")
    if correction_id and changed.rowcount == 1:
        session.execute(
            update(Correction)
            .where(Correction.id == correction_id, Correction.status == "opened")
            .values(status="completed")
        )
    ensure_snapshot(session, archive, sub)
