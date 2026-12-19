"""Authorized submission queries and response projections."""

from collections import defaultdict
from typing import Any, cast

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ..access import supervised_students
from ..assessments.rules import ASSESSMENT_KINDS, preview
from ..db import (
    AIJob,
    AnnualReview,
    Archive,
    Correction,
    Decision,
    File,
    ReviewChange,
    Submission,
    Version,
)
from ..model_client.requests import SEMANTIC_REVIEW_MODES
from . import annual
from .forms import ACHIEVEMENT_KINDS
from .review import assess


def latest_review_job(submission_id: Any, version_id: Any):
    return (
        select(AIJob)
        .where(AIJob.submission_id == submission_id, AIJob.version_id == version_id)
        .order_by(AIJob.created_at.desc(), AIJob.id.desc())
        .limit(1)
    )


def latest_suggestion(
    session: Session, sub: Submission, version: Version
) -> tuple[dict[str, Any], AIJob | None]:
    job = session.scalar(latest_review_job(sub.id, version.id))
    result = cast(dict[str, Any] | None, job.result) if job else None
    if (
        job
        and assessment_job_status(job) == "succeeded"
        and result
        and result.get("assessment")
    ):
        return result["assessment"], job
    snapshot = cast(dict[str, Any], version.snapshot)
    return (
        preview(
            sub.kind,
            snapshot["scoring_form"]
            if "scoring_form" in snapshot and snapshot["scoring_form"] is not None
            else snapshot["form"],
            snapshot["requirements"],
        ),
        job,
    )


def assessment_job_status(job):
    # Older jobs stored processing success even when scoring failed.
    if job.status == "succeeded" and (job.result or {}).get("assessment_error"):
        return "failed"
    return job.status


def student_action_advice(status: str | None, kind: str | None) -> dict[str, str]:
    if status == "archived":
        if kind in ACHIEVEMENT_KINDS:
            return {
                "action": "progress_update",
                "advice": "当前归档认定继续有效；请学生查看具体问题后，通过「更新成果进展」修改材料并补充证明重新提交。",
            }
        return {
            "action": "correction_request",
            "advice": "当前归档认定继续有效；请学生查看具体问题后，通过「申请更正」修改材料并补充证明。",
        }
    if status == "returned":
        return {
            "action": "edit_and_resubmit",
            "advice": "材料已退回补正，请按具体意见修改表单或补充证明材料后重新提交。",
        }
    return {
        "action": "edit_and_resubmit",
        "advice": "发现待学生核实或补充的材料问题，请查看审核意见并补充修改。",
    }


def material_outcome(
    job: Any, *, status: str | None = None, kind: str | None = None
) -> dict[str, Any]:
    if not job:
        return {"state": "not_started", "label": "尚未启动", "issues": 0}
    result: dict[str, Any] = job.result or {}
    if result.get("assessment_error"):
        return {"state": "failed", "label": "自动评分失败，待教师复核", "issues": 0}
    if job.config.get("mode") not in SEMANTIC_REVIEW_MODES:
        return {"state": "not_agent", "label": "未执行 Agent 审核", "issues": 0}
    if job.status != "succeeded":
        labels = {
            "queued": "等待 Agent",
            "running": "Agent 审核中",
            "failed": "Agent 执行失败",
            "cancelled": "已取消",
        }
        return {
            "state": job.status,
            "label": labels.get(job.status, job.status),
            "issues": 0,
        }
    outcome, reason = assess(job)
    label = reason
    if outcome == "student_action_required":
        if status == "archived":
            label = (
                "历史复查发现材料问题，当前归档仍有效；请学生通过「更新成果进展」修改并补充证明后重新提交"
                if kind in ACHIEVEMENT_KINDS
                else "历史复查发现材料问题，当前归档仍有效；请学生按审核意见申请更正并补充证明"
            )
        elif status == "returned":
            label = "已退回学生修改并补充证明"
    checks: list[dict[str, Any]] = result.get("checks", [])
    return {
        "state": outcome,
        "label": label,
        "issues": sum(
            c.get("conclusion") not in ("compliant", "not_applicable") for c in checks
        ),
    }


def ordinary_review_fields(
    job: Any,
    *,
    status: str | None = None,
    kind: str | None = None,
    active: bool = True,
) -> dict[str, Any]:
    job_state = assess(job)[0] if job else None
    institution_required = bool(
        active
        and job is not None
        and status == "pending_review"
        and job_state == "exception"
    )
    student_action_required = bool(
        active
        and job is not None
        and kind not in ASSESSMENT_KINDS
        and status in ("pending_review", "returned", "archived")
        and job_state == "student_action_required"
    )
    return {
        "outcome": material_outcome(job, status=status, kind=kind),
        "institution_required": institution_required,
        "student_action_required": student_action_required,
        "student_action": (
            student_action_advice(status, kind) if student_action_required else None
        ),
    }


def latest_job_ids(visible):
    return (
        select(
            AIJob.id,
            AIJob.submission_id,
            func.row_number()
            .over(
                partition_by=AIJob.submission_id,
                order_by=(AIJob.created_at.desc(), AIJob.id.desc()),
            )
            .label("rank"),
        )
        .join(
            visible,
            and_(
                AIJob.submission_id == visible.c.id,
                AIJob.version_id == visible.c.current_version_id,
            ),
        )
        .subquery()
    )


def current_review_rows(session, *conditions):
    visible = (
        select(Submission.id, Submission.current_version_id)
        .where(*conditions, Submission.current_version_id.is_not(None))
        .cte("visible")
    )
    latest = latest_job_ids(visible)
    return session.execute(
        select(Submission, Version, AnnualReview, AIJob)
        .join(visible, visible.c.id == Submission.id)
        .join(Version, Version.id == Submission.current_version_id)
        .outerjoin(AnnualReview, AnnualReview.version_id == Version.id)
        .outerjoin(
            latest, and_(latest.c.submission_id == visible.c.id, latest.c.rank == 1)
        )
        .outerjoin(AIJob, AIJob.id == func.coalesce(AnnualReview.job_id, latest.c.id))
        .order_by(Submission.created_at.desc())
    )


def review_todo_scope(user):
    scope = annual.todo_scope(user)
    if user.role == "teacher":
        scope = and_(
            scope,
            or_(
                annual.current_scope(),
                Submission.kind.in_(ASSESSMENT_KINDS),
                Submission.status != "pending_review",
                Submission.reviewer_id == user.id,
            ),
        )
    return scope


def review_queue(session: Any, user: Any) -> list[dict[str, Any]]:
    allowed = Submission.student_id == user.id
    if user.role in ("teacher", "manager"):
        allowed = allowed | Submission.student_id.in_(supervised_students(user))
    rows: list[tuple[Any, Any, Any, Any]] = list(
        current_review_rows(session, allowed, review_todo_scope(user))
    )
    result: list[dict[str, Any]] = []
    for sub, version, review, job in rows:
        view = annual.projection(user, sub, version, review, job)
        entry: dict[str, Any] = (
            queue_entry(sub.id, version.id, sub.status, job, kind=sub.kind)
            if not view
            else {
                "submission_id": sub.id,
                "version_id": version.id,
                "job_id": job.id if job else None,
                "job_status": job.status if job else None,
                "simulation": bool(job and job.config.get("simulation")),
                "mode": job.config.get("mode") if job else None,
                "error": job.error if job else None,
                "business_status": sub.status,
                **annual.queue_fields(view),
            }
        )
        result.append(entry)
    return result


def operations_jobs():
    latest = (
        latest_review_job(Submission.id, Submission.current_version_id)
        .with_only_columns(AIJob.id)
        .correlate(Submission)
        .scalar_subquery()
    )
    return (
        select(AIJob)
        .join(Submission, Submission.current_version_id == AIJob.version_id)
        .outerjoin(AnnualReview, AnnualReview.version_id == AIJob.version_id)
        .where(
            Submission.status == "pending_review",
            annual.current_scope(),
            AIJob.id == func.coalesce(AnnualReview.job_id, latest),
            (AIJob.status.in_(("failed", "cancelled")))
            | (~AIJob.config["mode"].as_string().in_(SEMANTIC_REVIEW_MODES))
            | (AnnualReview.version_id.is_(None) & (AIJob.status == "succeeded")),
        )
    )


def queue_entry(
    sid: Any, vid: Any, status: Any, job: Any, *, kind: Any = None
) -> dict[str, Any]:
    return {
        "submission_id": sid,
        "version_id": vid,
        "job_id": job.id if job else None,
        "job_status": assessment_job_status(job) if job else None,
        "simulation": bool(job and job.config.get("simulation")),
        "mode": job.config.get("mode") if job else None,
        **ordinary_review_fields(job, status=status, kind=kind, active=True),
        "error": job.error if job else None,
        "business_status": status,
        "annual_review": None,
    }


def _by_submission(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.submission_id].append(row)
    return grouped


def serialize_page(session, user, rows):
    if not rows:
        return []
    ids = [sub.id for sub in rows]
    versions = _by_submission(
        session.scalars(
            select(Version)
            .where(Version.submission_id.in_(ids))
            .order_by(Version.number)
        )
    )
    by_version = {v.id: v for group in versions.values() for v in group}
    decisions = defaultdict(list)
    if by_version:
        for decision in session.scalars(
            select(Decision)
            .join(Version, Version.id == Decision.version_id)
            .where(Version.submission_id.in_(ids))
            .order_by(Decision.version_id)
        ):
            decisions[by_version[decision.version_id].submission_id].append(decision)

    def history(model):
        return _by_submission(
            session.scalars(
                select(model)
                .where(model.submission_id.in_(ids))
                .order_by(model.created_at)
            )
        )

    corrections, jobs, changes = (
        history(Correction),
        history(AIJob),
        history(ReviewChange),
    )
    visible_files = {
        sub.id: {
            fid for v in versions[sub.id] for fid in v.snapshot.get("file_ids", [])
        }
        for sub in rows
    }
    for sub in rows:
        if user.id == sub.student_id:
            visible_files[sub.id].update(sub.draft.get("file_ids", []))
    files = defaultdict(list)
    if any(visible_files.values()):
        for file in session.scalars(
            select(File).where(File.submission_id.in_(ids)).order_by(File.id)
        ):
            if file.id in visible_files[file.submission_id]:
                files[file.submission_id].append(file)
    archive_ids = [s.effective_archive_id for s in rows if s.effective_archive_id]
    archives = (
        {
            a.id: a
            for a in session.scalars(select(Archive).where(Archive.id.in_(archive_ids)))
        }
        if archive_ids
        else {}
    )
    annual_ids = [
        sub.current_version_id
        for sub in rows
        if sub.kind == "annual" and sub.current_version_id
    ]
    reviews = (
        {
            review.version_id: review
            for review in session.scalars(
                select(AnnualReview).where(AnnualReview.version_id.in_(annual_ids))
            )
        }
        if annual_ids
        else {}
    )
    result = []
    for sub in rows:
        archive = archives.get(sub.effective_archive_id)
        current = by_version.get(sub.current_version_id)
        review = reviews.get(sub.current_version_id)
        job = max(
            (
                j
                for j in jobs[sub.id]
                if j.version_id == sub.current_version_id
                and (not review or j.id == review.job_id)
            ),
            key=lambda j: (j.created_at, j.id),
            default=None,
        )
        result.append(
            _record(
                user,
                sub,
                versions[sub.id],
                decisions[sub.id],
                corrections[sub.id],
                jobs[sub.id],
                changes[sub.id],
                files[sub.id],
                archive,
                by_version[archive.version_id] if archive else None,
            )
            | {
                "annual_review": annual.projection(
                    user,
                    sub,
                    cast(Version | None, current),
                    cast(AnnualReview | None, review),
                    cast(AIJob | None, job),
                )
            }
        )
    return result


def serialize(session, user, sub):
    return serialize_page(session, user, [sub])[0]


def _record(
    user,
    sub,
    versions,
    decisions,
    corrections,
    ai_jobs,
    changes,
    files,
    archive,
    archived_version,
):
    file_roles = {}
    for version in versions:
        file_roles.update(version.snapshot.get("file_roles", {}))
    if user.id == sub.student_id:
        file_roles.update(sub.draft.get("file_roles", {}))
    return dict(
        created_at=sub.created_at,
        files=[
            dict(
                id=f.id,
                name=f.name,
                size=f.size,
                media_type=f.media_type,
                sha256=f.sha256,
                role=file_roles.get(f.id, "other_proof"),
            )
            for f in files
        ],
        effective_archive=dict(
            id=archive.id,
            version_id=archive.version_id,
            number=archived_version.number,
            snapshot=archived_version.snapshot,
            created_at=archive.created_at,
        )
        if archive
        else None,
        corrections=[
            dict(
                id=c.id,
                reason=c.reason,
                status=c.status,
                opinion=c.opinion,
                archive_id=c.archive_id,
            )
            for c in corrections
        ],
        ai_jobs=[
            dict(
                id=j.id,
                status=assessment_job_status(j),
                version_id=j.version_id,
                mode=j.config["mode"],
            )
            for j in ai_jobs
        ],
        reviewer_changes=[
            dict(
                reviewer_id=c.reviewer_id,
                actor_id=c.actor_id,
                reason=c.reason,
                created_at=c.created_at,
            )
            for c in changes
        ],
        id=sub.id,
        student_id=sub.student_id,
        kind=sub.kind,
        task_id=sub.task_id,
        reviewer_id=sub.reviewer_id,
        status=sub.status,
        lock_version=sub.lock_version,
        current_version_id=sub.current_version_id,
        effective_archive_id=sub.effective_archive_id,
        draft=sub.draft if user.id == sub.student_id else None,
        versions=[
            dict(
                id=v.id,
                number=v.number,
                snapshot=v.snapshot,
                created_at=v.created_at,
            )
            for v in versions
        ],
        decisions=[
            dict(
                version_id=d.version_id,
                outcome=d.outcome,
                opinion=d.opinion,
                reviewer_id=d.reviewer_id,
                actor_type=d.actor_type,
                ai_job_id=d.ai_job_id,
                created_at=d.created_at,
            )
            for d in decisions
        ],
    )


def submissions_page(session, user, offset, limit):
    if user.role == "student":
        condition = Submission.student_id == user.id
    else:
        condition = and_(
            Submission.student_id.in_(supervised_students(user)),
            Submission.current_version_id.is_not(None),
        )
    rows = session.scalars(
        select(Submission)
        .where(condition)
        .order_by(Submission.created_at.desc(), Submission.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return serialize_page(session, user, rows)
