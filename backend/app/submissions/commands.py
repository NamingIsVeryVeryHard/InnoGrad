"""Transactional submission writes shared by HTTP and the worker."""

import hashlib
import json
import os
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from ..assessments.batch import ConfirmInput

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..access import can_read, relation
from ..model_client.requests import SEMANTIC_REVIEW_MODES, job_config
from ..assessments.rules import (
    ASSESSMENT_KINDS,
    eligible_scholarship_form,
    final_result,
)
from ..db import (
    AIJob,
    AnnualReview,
    Archive,
    AssessmentAppeal,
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
from . import annual
from .forms import (
    ACHIEVEMENT_KINDS,
    default_requirements_for_kind,
    normalize_file_roles,
    validate_submission_form,
)
from .notifications import record_review_notification
from .queries import latest_review_job, latest_suggestion, operations_jobs
from .references import (
    ReferenceValidationError,
    resolve_submission_references,
    task_requirements_dict,
)


class CommandError(Exception):
    def __init__(self, status_code: int, detail: object) -> None:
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


def _review_job(
    sub,
    version,
    actor_id,
    files,
    *,
    on_submit=False,
    clarifications=None,
    unresolved_checks=None,
    workflow=None,
):
    pack = {
        "kind": sub.kind,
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
    if clarifications:
        pack["clarifications"] = clarifications
    if unresolved_checks:
        pack["unresolved_checks"] = unresolved_checks
    error = None
    try:
        config = job_config(ordinary=sub.kind not in ASSESSMENT_KINDS)
        if workflow:
            config["workflow"] = workflow
        if (
            sub.kind == "annual"
            and config["workflow"] == "agent"
            and config["mode"] not in annual.SEMANTIC_REVIEW_MODES
        ):
            raise ValueError("年度 Agent 服务未配置")
    except ValueError as exc:
        if not on_submit:
            raise CommandError(422, "AI 服务配置不完整，请联系管理员") from exc
        config = {
            "mode": "disabled",
            "workflow": workflow or version.snapshot["review_workflow"],
        }
        error = "材料已保存。自动审核服务待配置，请联系管理员。配置完成后可重新审核。"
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


def lock_assessment_task(session: Session, task_id: str) -> Task:
    # SQLite ignores FOR UPDATE. Acquire its write lock before reading the batch.
    if session.get_bind().dialect.name == "sqlite":
        session.execute(
            update(Task)
            .where(Task.id == task_id)
            .values(publication_status=Task.publication_status)
        )
    task = session.get(Task, task_id, with_for_update=True, populate_existing=True)
    if (
        not task
        or cast(dict[str, object], task.requirements).get("kind")
        not in ASSESSMENT_KINDS
    ):
        raise CommandError(404, "评审任务不存在")
    return task


def editable_assessment_task(
    session: Session, sub: Submission, *, allow_review: bool = False
) -> Task:
    if not sub.task_id:
        raise CommandError(404, "评审任务不存在")
    task = lock_assessment_task(session, sub.task_id)
    if task.published_at:
        raise CommandError(409, "成绩已发布，不能再修改")
    if (
        task.assessment_status == "ready_to_publish"
        and sub.status != "returned"
        and not allow_review
    ):
        raise CommandError(409, "核对期已结束")
    return task


def can_correct_assessment(session: Session, sub: Submission, task: Task) -> bool:
    return (
        task.assessment_status == "reviewing"
        and sub.status in ("pending_review", "approved", "archived")
        and not _pending_appeal(session, sub.id)
        and not _active_correction(session, sub.id)
    )


def correct_assessment(
    session: Session,
    actor: User,
    task: Task,
    sub: Submission,
    version_id: str,
    expected_lock: int,
) -> dict[str, object]:
    if actor.role != "student" or actor.id != sub.student_id:
        raise CommandError(403, "只有学生本人可更正材料")
    if sub.current_version_id != version_id or not can_correct_assessment(
        session, sub, task
    ):
        raise CommandError(409, "当前版本不可更正，请刷新")
    cas(session, sub, expected_lock, status="returned")
    session.add(
        Audit(
            actor_id=actor.id,
            action="assessment.correction_opened",
            object_id=version_id,
        )
    )
    return {"status": sub.status, "lock_version": sub.lock_version}


def submit(session, actor, submission_id, expected_lock, root, supplement=None):
    sub, actor = _visible_submission(session, actor, submission_id, owner=True)
    actor_id = actor.id
    if not annual.can_edit(session, sub):
        raise CommandError(409, "当前状态不能提交")
    current = (
        session.get(Version, sub.current_version_id) if sub.current_version_id else None
    )
    _, prior_job, prior_issues = _annual_history(session, sub, current)
    routed = current and annual.enabled(sub, current.snapshot, prior_job)
    workflow = "agent" if routed else os.getenv("REVIEW_WORKFLOW", "agent")
    if supplement and not routed:
        raise CommandError(409, "只有启用 Agent 审核的年度报告可以提交疑点补证")
    draft = sub.draft
    task = session.get(Task, sub.task_id) if sub.task_id else None
    typed_sub = cast(Submission, sub)
    if typed_sub.kind in ASSESSMENT_KINDS:
        assessment_task = editable_assessment_task(cast(Session, session), typed_sub)
        if (
            assessment_task.assessment_status == "ready_to_publish"
            and typed_sub.status != "returned"
        ):
            raise CommandError(409, "核对期已结束")
        assessment_task.publication_status = "reviewing"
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

    clarifications = []
    if routed:
        unresolved = [
            i for i in prior_issues if i["state"] in ("needs_evidence", "returned")
        ]
        form_changed = form != current.snapshot["form"]
        for issue in unresolved:
            clarifications.append(
                {
                    "rule_id": issue["id"],
                    "file_id": None,
                    "page_number": None,
                    "statement": issue["student_note"]
                    or "请复核前一版本尚未核实的项目。",
                    "form_changed": form_changed,
                    "carried_issue": not issue["student_note"],
                }
            )
        if supplement:
            _active_issue(
                unresolved,
                supplement["issue_id"],
                states=("needs_evidence", "returned"),
            )
            clarifications = [
                i for i in clarifications if i["rule_id"] != supplement["issue_id"]
            ]
            clarifications.append(
                {**_clarification(supplement, ids), "form_changed": form_changed}
            )
    typed_task = cast(Task | None, task)
    try:
        refs, rule = resolve_submission_references(
            cast(Session, session),
            typed_sub,
            cast(str, actor_id),
            typed_task,
            form,
            cast(list[str], draft.get("reference_ids", [])),
        )
    except ReferenceValidationError as exc:
        raise CommandError(exc.status_code, exc.detail) from exc
    requirements = task_requirements_dict(
        typed_task, default_requirements_for_kind(typed_sub.kind)
    )
    scoring_form: dict[str, object] | None = None
    if typed_sub.kind == "scholarship" and rule.explicit:
        try:
            scoring_form = eligible_scholarship_form(form, refs, requirements)
        except ValueError as exc:
            raise CommandError(422, str(exc)) from exc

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
            "review_workflow": workflow,
            "correction_id": correction_id,
            "form": form,
            **(
                {"student_name": cast(User, actor).name}
                if typed_sub.kind in ("paper", "patent")
                else {}
            ),
            **({"scoring_form": scoring_form} if scoring_form is not None else {}),
            "file_ids": ids,
            "file_roles": normalize_file_roles(
                ids, draft.get("file_roles"), kind=sub.kind
            ),
            "references": refs,
            "requirements": requirements,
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
        sub,
        version,
        actor_id,
        [files[fid] for fid in ids],
        on_submit=True,
        clarifications=clarifications,
        workflow=workflow,
    )
    session.add(job)
    if annual.enabled(sub, version.snapshot, job):
        session.flush()
        session.add(AnnualReview(version_id=version.id, job_id=job.id))
    event = Outbox(
        id=uid(),
        kind="submission.version_created",
        aggregate_id=sub.id,
        payload={"version_id": version.id, "ai_job_id": job.id},
    )
    session.add_all(
        [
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


def _annual_history(session, sub, version):
    if not version or sub.kind != "annual":
        return None, None, []
    review, job = annual.review_job(session, sub, version)
    issues = (
        review.issues
        if review
        else (
            annual.issues_from_report(job)
            if job
            and job.status == "succeeded"
            and annual.report_complete(job.result or {})
            else []
        )
    )
    return review, job, issues


def _active_issue(issues, issue_id, states=("needs_evidence",)):
    for issue in issues:
        if issue["id"] == issue_id and issue["state"] in states:
            return issue
    raise CommandError(409, "该疑点已变化或不能执行此操作")


def _clarification(body, file_ids):
    file_id = body.get("file_id")
    page = body.get("page_number")
    paragraph = body.get("paragraph_id")
    if file_id and file_id not in file_ids:
        raise CommandError(422, "请选择该提交版本的原件")
    if (page is not None or paragraph) and not file_id:
        raise CommandError(422, "指定原文位置时必须选择附件")
    return {
        "rule_id": body["issue_id"],
        "statement": body["note"],
        "file_id": file_id,
        "page_number": page,
        **({"paragraph_id": paragraph} if paragraph else {}),
    }


def _annual_current(session, actor, submission_id, version_id, *, student):
    sub, actor = _visible_submission(session, actor, submission_id, owner=student)
    if not student and not annual.adjudicator(actor, sub.reviewer_id):
        raise CommandError(403, "没有争议项裁定权限")
    if sub.current_version_id != version_id or sub.status != "pending_review":
        raise CommandError(409, "该版本已变化或已处理")
    version = session.get(Version, version_id)
    review, job, issues = _annual_history(session, sub, version)
    if not job or not annual.enabled(sub, version.snapshot, job):
        raise CommandError(409, "该版本未启用年度报告分流")
    return sub, version, review, job, issues


def _save_annual(session, review, job, issues):
    if review is None:
        review = AnnualReview(version_id=job.version_id, job_id=job.id)
        session.add(review)
    else:
        review.job_id = job.id
    annual.set_issues(review, issues)
    return review


def supplement_annual(session, actor, submission_id, body):
    sub, version, review, prior, issues = _annual_current(
        session, actor, submission_id, body.version_id, student=True
    )
    issue = _active_issue(issues, body.issue_id)
    if prior.status != "succeeded":
        raise CommandError(409, "系统正在处理该版本，请稍后刷新")
    clarification = _clarification(body.model_dump(), version.snapshot["file_ids"])
    clarifications = {
        item["rule_id"]: item for item in prior.input_pack.get("clarifications", [])
    }
    clarifications[body.issue_id] = clarification
    cas(session, sub, body.expected_lock_version)
    files = _files_by_id(session, version.snapshot["file_ids"])
    job = _review_job(
        sub,
        version,
        actor.id,
        [files[fid] for fid in version.snapshot["file_ids"]],
        on_submit=True,
        workflow="agent",
        clarifications=list(clarifications.values()),
        unresolved_checks=[
            {"rule_id": item["rule_id"], "explanation": item["explanation"]}
            for item in issues
            if item["state"] == "needs_evidence"
            and item["rule_id"] not in clarifications
            and item["rule_id"] not in annual.LOCAL_CHECKS | annual.SYSTEM_ISSUES
        ],
    )
    session.add(job)
    session.flush()
    _save_annual(
        session,
        review,
        job,
        [
            {**item, "student_note": body.note} if item is issue else item
            for item in issues
        ],
    )
    session.add(
        Audit(actor_id=actor.id, action="annual_review.supplemented", object_id=job.id)
    )
    return {"id": job.id, "status": job.status, "lock_version": sub.lock_version}


def appeal_annual(session, actor, submission_id, body):
    sub, version, review, job, issues = _annual_current(
        session, actor, submission_id, body.version_id, student=True
    )
    issue = _active_issue(issues, body.issue_id)
    if annual.workflow_state(sub.status, review, job) not in (
        "needs_evidence",
        "disputed",
    ):
        raise CommandError(409, "系统正在处理该版本，请稍后刷新")
    cas(session, sub, body.expected_lock_version)
    _save_annual(
        session,
        review,
        job,
        [
            {**item, "state": "disputed", "student_note": body.note}
            if item is issue
            else item
            for item in issues
        ],
    )
    session.add(
        Audit(actor_id=actor.id, action="annual_review.appealed", object_id=version.id)
    )
    return {"state": "disputed", "lock_version": sub.lock_version}


def decide_annual(session, actor, submission_id, body):
    sub, version, review, job, issues = _annual_current(
        session, actor, submission_id, body.version_id, student=False
    )
    issue = _active_issue(issues, body.issue_id, states=("disputed",))
    cas(session, sub, body.expected_lock_version)
    decision = dict(
        outcome=body.outcome,
        opinion=body.opinion,
        reviewer_id=actor.id,
        created_at=now(),
    )
    issues = [
        {**item, "state": body.outcome, "decision": decision} if item is issue else item
        for item in issues
    ]
    if job.status == "succeeded" and body.outcome == "approved":
        issues = annual.issues_from_report(job, issues)
    review = _save_annual(session, review, job, issues)
    _finish_annual(session, sub, job, issues, actor_id=actor.id)
    session.add(
        Audit(actor_id=actor.id, action="annual_review.decided", object_id=version.id)
    )
    return {
        "state": annual.workflow_state(sub.status, review, job),
        "status": sub.status,
        "lock_version": sub.lock_version,
    }


def _finish_annual(session, sub, job, issues, *, actor_id=None):
    if any(issue["state"] == "disputed" for issue in issues):
        return
    if any(issue["state"] == "returned" for issue in issues):
        if actor_id is not None:
            _record_decision(
                session,
                sub,
                sub.lock_version,
                job.version_id,
                "returned",
                "争议项已裁定，请按分项意见修改。",
                actor_id=actor_id,
            )
        return
    if job.status != "succeeded" or any(
        issue["state"] == "needs_evidence" for issue in issues
    ):
        return
    if actor_id is None:
        student = session.get(User, sub.student_id)
        reviewer = session.get(User, sub.reviewer_id)
        if (
            not student
            or not student.enabled
            or not reviewer
            or not reviewer.enabled
            or not relation(session, sub.reviewer_id, sub.student_id)
        ):
            job.status = "failed"
            job.error = "账号或指导授权已变化，请技术运维检查后重试"
            return
    _record_decision(
        session,
        sub,
        sub.lock_version,
        job.version_id,
        "approved",
        "当前版本的审核和争议项处理已完成。",
        actor_id=actor_id,
        job_id=job.id if actor_id is None else None,
    )


def apply_annual_result(session, sub, job):
    if job.status != "succeeded":
        return
    version = session.get(Version, job.version_id)
    review, prior = annual.review_job(session, sub, version)
    if not prior or prior.id != job.id:
        return
    # 草稿保存可以更新锁号。只要版本与作业仍是当前的，审核结果就能继续落盘。
    claimed = session.execute(
        update(Submission)
        .where(
            Submission.id == sub.id,
            Submission.current_version_id == job.version_id,
            Submission.status == "pending_review",
        )
        .values(lock_version=Submission.lock_version + 1)
    )
    if not claimed.rowcount:
        return
    session.refresh(sub)
    if review:
        session.refresh(review)
        if review.job_id != job.id:
            return
    _, current, issues = _annual_history(session, sub, version)
    if not current or current.id != job.id:
        return
    new_issues = annual.issues_from_report(job, issues)
    _save_annual(session, review, job, new_issues)
    _finish_annual(session, sub, job, new_issues)


def retry_annual_operations(session, actor, job_id):
    job = session.scalar(operations_jobs().where(AIJob.id == job_id))
    if not job:
        raise CommandError(409, "该运维作业已处理或不属于当前版本")
    try:
        config = job_config()
    except ValueError as exc:
        raise CommandError(422, "请先恢复 Agent 服务配置") from exc
    if config["mode"] not in annual.SEMANTIC_REVIEW_MODES:
        raise CommandError(422, "请先恢复 Agent 服务配置")
    sub = session.get(Submission, job.submission_id)
    review = session.get(AnnualReview, job.version_id)
    if not annual.needs_operations(review, job):
        raise CommandError(409, "该版本当前无需技术运维处理")
    if (
        not _update_submission(
            session,
            sub,
            sub.lock_version,
            Submission.current_version_id == job.version_id,
            Submission.status == "pending_review",
        )
        or session.scalar(operations_jobs().where(AIJob.id == job_id)) is None
    ):
        raise CommandError(409, "该运维作业已处理或不属于当前版本")
    retry = AIJob(
        id=uid(),
        submission_id=sub.id,
        version_id=job.version_id,
        requested_by=actor.id,
        input_pack=job.input_pack,
        input_hash=job.input_hash,
        config={**config, "workflow": "agent"},
        status="queued",
    )
    session.add(retry)
    session.flush()
    _save_annual(session, review, retry, review.issues if review else [])
    session.add(
        Audit(
            actor_id=actor.id,
            action="annual_review.operations_retried",
            object_id=retry.id,
        )
    )
    return {"id": retry.id, "status": "queued"}


def rerun_review(session, actor, submission_id, version_id):
    sub, actor = _visible_submission(session, actor, submission_id)
    actor_id = actor.id
    version = session.get(Version, version_id)
    if not version or version.submission_id != sub.id:
        raise CommandError(404, "提交版本不存在")
    prior = (
        annual.review_job(session, sub, version)[1] if sub.kind == "annual" else None
    )
    if annual.enabled(sub, version.snapshot, prior):
        if version_id != sub.current_version_id or sub.status != "pending_review":
            raise CommandError(409, "已处理的年度报告版本仅供查阅")
        if prior and prior.status in ("queued", "running"):
            return {"id": prior.id, "status": prior.status}
        raise CommandError(409, "请通过年度报告补证或运维队列发起复审")
    if sub.kind in ASSESSMENT_KINDS:
        assessment = cast(Submission, sub)
        editable_assessment_task(cast(Session, session), assessment)
        if version_id != assessment.current_version_id:
            raise CommandError(409, "申报已更新，请刷新后核对当前版本")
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
    if annual.enabled(sub, version.snapshot, job):
        if version.id != sub.current_version_id or sub.status != "pending_review":
            raise CommandError(409, "已处理的年度报告版本仅供查阅")
        if actor.id != sub.student_id and not annual.adjudicator(
            actor, sub.reviewer_id
        ):
            raise CommandError(403, "无权启动此版本的年度审核")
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
        and os.getenv("REVIEW_WORKFLOW", "agent") == "agent"
    ):
        raise CommandError(403, "没有本次复核权限")
    return sub


def assessment_reviewer(
    session: Session, actor: User, submission_id: str
) -> Submission:
    sub, actor = cast(
        tuple[Submission, User], _visible_submission(session, actor, submission_id)
    )
    if sub.kind not in ASSESSMENT_KINDS:
        raise CommandError(422, "材料类别不支持此评审")
    if actor.role != "teacher" or sub.reviewer_id != actor.id:
        raise CommandError(403, "只有任务指定且仍有指导权限的复核教师可核定评分")
    return sub


def confirm_assessment(
    session: Session, actor: User, submission_id: str, body: "ConfirmInput"
) -> dict[str, Any]:
    sub = assessment_reviewer(session, actor, submission_id)
    editable_assessment_task(session, sub, allow_review=True)
    if sub.current_version_id != body.version_id or sub.status != "pending_review":
        raise CommandError(409, "版本已变化或已处理，请刷新")
    version = session.get(Version, body.version_id)
    if version is None:
        raise CommandError(409, "版本已变化或已处理，请刷新")
    result: dict[str, Any] = {}
    conclusion = "returned"
    if body.outcome == "approved":
        try:
            snapshot = cast(dict[str, Any], version.snapshot)
            result = final_result(sub.kind, body, snapshot["requirements"])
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
    if annual.state_for(session, sub) is not None:
        raise CommandError(409, "请通过年度报告的争议项裁定入口处理")
    if os.getenv("REVIEW_WORKFLOW", "agent") == "agent":
        from .review import assess

        latest = session.scalar(latest_review_job(sub.id, version_id))
        if not latest or assess(latest)[0] != "exception":
            raise CommandError(409, "仅在自动审核中断或需要人工核实时，才可由机构复核")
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
    elif outcome == "returned":
        record_review_notification(
            cast(Session, session),
            cast(Submission, sub),
            cast(str, version_id),
            "returned",
        )
    action = f"agent.review_{outcome}" if job_id is not None else f"review.{outcome}"
    session.add(
        Audit(actor_id=actor_id, action=audit_action or action, object_id=version_id)
    )
    return decision


def _agent_authorization_valid(session: Any, sub: Submission) -> bool:
    student = session.get(User, sub.student_id)
    reviewer = session.get(User, sub.reviewer_id)
    return bool(
        student
        and student.enabled
        and reviewer
        and reviewer.enabled
        and relation(session, sub.reviewer_id, sub.student_id)
    )


def apply_auto_decision(session: Any, job: Any) -> None:
    from .review import assess, student_return_opinion

    sub = session.get(Submission, job.submission_id)
    if sub and annual.enabled(sub, job.input_pack["snapshot"], job):
        apply_annual_result(session, sub, job)
        return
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
    if job.config.get("mode") not in SEMANTIC_REVIEW_MODES:
        return
    outcome, reason = assess(job)
    base_result: dict[str, Any] = job.result or {}
    if outcome == "student_action_required":
        if not _agent_authorization_valid(session, sub):
            job.result = {
                **base_result,
                "routing": {
                    "state": "exception",
                    "reason": "账号或指导授权已变化，需机构核验",
                },
            }
            record_review_notification(
                session, sub, job.version_id, "institution_required"
            )
            return
        job.result = {
            **base_result,
            "routing": {"state": outcome, "reason": reason},
        }
        _record_decision(
            session,
            sub,
            sub.lock_version,
            job.version_id,
            "returned",
            student_return_opinion(job),
            job_id=job.id,
        )
        return
    if job.config.get("workflow") != "agent":
        return
    if job.status != "cancelled":
        job.result = {**base_result, "routing": {"state": outcome, "reason": reason}}
    if outcome != "passed":
        if outcome == "exception":
            record_review_notification(
                session, sub, job.version_id, "institution_required"
            )
        return
    if not _agent_authorization_valid(session, sub):
        job.result = {
            **base_result,
            "routing": {
                "state": "exception",
                "reason": "账号或指导授权已变化，需机构核验",
            },
        }
        record_review_notification(session, sub, job.version_id, "institution_required")
        return
    _record_decision(
        session,
        sub,
        sub.lock_version,
        job.version_id,
        "approved",
        "材料检查完整，审核依据可查。",
        job_id=job.id,
    )


def _active_correction(session, submission_id):
    return session.scalar(
        select(Correction.id).where(
            Correction.submission_id == submission_id,
            Correction.status.in_(("pending", "opened")),
        )
    )


def _pending_appeal(session: Session, submission_id: str) -> str | None:
    return session.scalar(
        select(AssessmentAppeal.id)
        .where(
            AssessmentAppeal.submission_id == submission_id,
            AssessmentAppeal.status == "pending",
        )
        .limit(1)
    )


def correction_request_submission(
    session: Session, actor: User, submission_id: str
) -> Submission:
    sub, actor = cast(
        tuple[Submission, User], _visible_submission(session, actor, submission_id)
    )
    if actor.role not in ("student", "teacher", "manager"):
        raise CommandError(403, "没有更正申请权限")
    return sub


def request_correction(
    session: Session, actor: User, submission_id: str, expected_lock: int, reason: str
) -> dict[str, Any]:
    sub = correction_request_submission(session, actor, submission_id)
    if sub.kind in ASSESSMENT_KINDS:
        editable_assessment_task(session, sub)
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


def managed_correction(
    session: Session, actor: User, correction_id: str
) -> tuple[Submission, Correction]:
    row = session.get(Correction, correction_id, populate_existing=True)
    if row is None:
        raise CommandError(404, "更正申请不存在")
    sub, actor = cast(
        tuple[Submission, User], _visible_submission(session, actor, row.submission_id)
    )
    if actor.role != "manager":
        raise CommandError(403, "只有范围内管理教师可处理更正")
    return sub, row


def handle_correction(
    session: Session,
    actor: User,
    correction_id: str,
    expected_lock: int,
    outcome: str,
    opinion: str,
) -> dict[str, Any]:
    sub, row = managed_correction(session, actor, correction_id)
    if sub.kind in ASSESSMENT_KINDS:
        editable_assessment_task(session, sub)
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
        if _pending_appeal(session, sub.id):
            raise CommandError(
                409, "当前存在待处理的成绩申诉，请先处理申诉后再同意更正"
            )
        draft = _archive_draft(session, row.archive_id, keep_references=True)
        cas(session, sub, expected_lock, status="returned", draft=draft)
        if _pending_appeal(session, sub.id):
            raise CommandError(
                409, "当前存在待处理的成绩申诉，请先处理申诉后再同意更正"
            )
        row.status = "opened"
    else:
        cas(session, sub, expected_lock)
        row.status = "rejected"
    row.handled_by, row.opinion = actor_id, opinion
    session.add(
        Audit(actor_id=actor_id, action=f"correction.{row.status}", object_id=row.id)
    )
    return {"status": row.status, "lock_version": sub.lock_version}


def open_progress_update(
    session: Session, actor: User, submission_id: str, expected_lock: int, reason: str
) -> dict[str, Any]:
    sub, actor = cast(
        tuple[Submission, User],
        _visible_submission(session, actor, submission_id, owner=True),
    )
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


def archive_approved(session: Session, event: Outbox):
    from ..growth.portraits import ensure_snapshot

    payload = cast(dict[str, Any], event.payload)
    decision = session.get(Decision, payload["decision_id"])
    version = session.get(Version, payload["version_id"])
    if (
        not decision
        or decision.outcome != "approved"
        or not version
        or decision.version_id != version.id
        or version.submission_id != event.aggregate_id
    ):
        raise ValueError("Invalid archive event")
    sub = session.get(Submission, event.aggregate_id)
    if sub is None:
        raise ValueError("Invalid archive event")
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
    correction_id = cast(dict[str, Any], version.snapshot).get("correction_id")
    archived = cast(CursorResult[object], changed).rowcount == 1
    if correction_id and archived:
        session.execute(
            update(Correction)
            .where(Correction.id == correction_id, Correction.status == "opened")
            .values(status="completed")
        )
    ensure_snapshot(session, archive, sub)
    if archived:
        record_review_notification(session, sub, version.id, "archived")
