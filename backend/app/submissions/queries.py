"""Authorized submission queries and response projections."""

from collections import defaultdict

from sqlalchemy import and_, func, select

from ..access import supervised_students
from ..assessments.rules import preview
from ..db import (
    AIJob,
    Archive,
    Correction,
    Decision,
    File,
    ReviewChange,
    Submission,
    Version,
)
from ..model_client.requests import SEMANTIC_REVIEW_MODES
from .review import assess


def latest_review_job(submission_id, version_id):
    return (
        select(AIJob)
        .where(AIJob.submission_id == submission_id, AIJob.version_id == version_id)
        .order_by(AIJob.created_at.desc(), AIJob.id.desc())
        .limit(1)
    )


def latest_suggestion(session, sub, version):
    job = session.scalar(latest_review_job(sub.id, version.id))
    if (
        job
        and assessment_job_status(job) == "succeeded"
        and (job.result or {}).get("assessment")
    ):
        return job.result["assessment"], job
    snapshot = version.snapshot
    return preview(sub.kind, snapshot["form"], snapshot["requirements"]), job


def assessment_job_status(job):
    # Older jobs stored processing success even when scoring failed.
    if job.status == "succeeded" and (job.result or {}).get("assessment_error"):
        return "failed"
    return job.status


def material_outcome(job):
    if not job:
        return {"state": "not_started", "label": "尚未启动", "issues": 0}
    if (job.result or {}).get("assessment_error"):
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
    return {
        "state": outcome,
        "label": reason,
        "issues": sum(
            c.get("conclusion") != "compliant"
            for c in (job.result or {}).get("checks", [])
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


def review_queue(session, user):
    allowed = Submission.student_id == user.id
    if user.role in ("teacher", "manager"):
        allowed = allowed | Submission.student_id.in_(supervised_students(user))
    visible = (
        select(
            Submission.id,
            Submission.current_version_id,
            Submission.created_at,
            Submission.status,
        )
        .where(allowed, Submission.current_version_id.is_not(None))
        .cte("visible")
    )
    latest = latest_job_ids(visible)
    rows = session.execute(
        select(visible.c.id, visible.c.current_version_id, visible.c.status, AIJob)
        .select_from(visible)
        .outerjoin(
            latest, and_(latest.c.submission_id == visible.c.id, latest.c.rank == 1)
        )
        .outerjoin(AIJob, AIJob.id == latest.c.id)
        .order_by(visible.c.created_at.desc())
    )
    return [queue_entry(sid, vid, status, job) for sid, vid, status, job in rows]


def queue_entry(sid, vid, status, job):
    return {
        "submission_id": sid,
        "version_id": vid,
        "job_id": job.id if job else None,
        "job_status": assessment_job_status(job) if job else None,
        "simulation": bool(job and job.config.get("simulation")),
        "mode": job.config.get("mode") if job else None,
        "outcome": material_outcome(job),
        "institution_required": assess(job)[0] == "exception" if job else False,
        "error": job.error if job else None,
        "business_status": status,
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
    result = []
    for sub in rows:
        archive = archives.get(sub.effective_archive_id)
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
