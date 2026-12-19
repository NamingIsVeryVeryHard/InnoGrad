"""Scoped assessment suggestions, teacher confirmations and task results."""

import csv
import hashlib
import io
import json
from datetime import datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy import and_, case, func, select, update
from sqlalchemy.orm import Session

from ..access import (
    audit,
    authenticated,
    error,
    finish,
    get_session,
    get_sub,
    replay,
    supervised_students,
)
from .annual import DIMENSIONS, PROFILE_NAMES, PROFILES
from .batch import (
    BatchConfirmInput,
    BatchConfirmItem,
    ConfirmInput,
    CorrectInput,
    PublishInput,
    ReviewDeadlineInput,
    DimensionInput,
    authorize_batch,
    confirm_batch,
    publication_items,
    review_reasons_for,
    row_triage_fields,
    validated_review_deadline,
)
from .rules import ASSESSMENT_KINDS, SCORE_FIELDS
from ..db import (
    Archive,
    AssessmentReview,
    Assignment,
    Correction,
    StudentProfile,
    Submission,
    Task,
    User,
    Version,
    now,
)
from ..submissions import commands
from ..submissions.queries import assessment_job_status, latest_suggestion

router = APIRouter()
__all__ = ["BatchConfirmInput", "ConfirmInput", "DimensionInput", "router"]


@router.get("/api/v1/assessments/schema")
def schema(user=Depends(authenticated)):
    return {
        "scholarship_fields": [
            {"key": k, "label": v[0], "max": v[1]} for k, v in SCORE_FIELDS.items()
        ],
        "annual_dimensions": DIMENSIONS,
        "profiles": [
            {"id": k, "name": PROFILE_NAMES[k], "weights": v}
            for k, v in PROFILES.items()
        ],
    }


def publication_fields(task: Task) -> dict[str, str | None]:
    return {
        "publication_status": task.assessment_status,
        "review_deadline": task.review_deadline,
        "published_at": task.published_at,
        "publish_note": task.publish_note,
    }


def review_fields(review: AssessmentReview) -> dict[str, Any]:
    return {
        "version_id": review.version_id,
        "conclusion": review.conclusion,
        "result": cast(dict[str, Any], review.result),
        "note": review.note,
        "created_at": review.created_at,
    }


@router.get("/api/v1/submissions/{ident}/assessment")
def assessment(
    ident: str, user=Depends(authenticated), session=Depends(get_session)
) -> dict[str, Any]:
    sub = get_sub(session, user, ident)
    if sub.kind not in ASSESSMENT_KINDS:
        error(422, "此材料不属于奖学金或中期考核")
    task = session.get(Task, sub.task_id)
    version = (
        session.get(Version, sub.current_version_id) if sub.current_version_id else None
    )
    result, job = latest_suggestion(session, sub, version) if version else (None, None)
    job_config = cast(dict[str, Any], job.config) if job else {}
    job_result = cast(dict[str, Any] | None, job.result) if job else None
    reviews = session.scalars(
        select(AssessmentReview)
        .join(Version)
        .where(Version.submission_id == sub.id)
        .order_by(AssessmentReview.created_at)
    ).all()
    current = next((r for r in reviews if r.version_id == sub.current_version_id), None)
    return {
        **publication_fields(task),
        "current_review": review_fields(current) if current else None,
        "result": current.result
        if current and current.conclusion != "returned"
        else result,
        "can_correct": user.role == "student"
        and commands.can_correct_assessment(session, sub, task),
        "expected_lock_version": sub.lock_version,
        "submission_id": sub.id,
        "version_id": sub.current_version_id,
        "rules": version.snapshot["requirements"] if version else task.requirements,
        "suggestion": result,
        "review_reasons": review_reasons_for(version, result, job),
        "can_review": bool(
            not task.published_at
            and sub.status == "pending_review"
            and user.role == "teacher"
            and sub.reviewer_id == user.id
        ),
        "agent": {
            "id": job.id,
            "status": assessment_job_status(job),
            "mode": job_config.get("mode"),
            "model": job_config.get("model"),
            "error": job.error,
            "progress": (job_result or {}).get("progress"),
            "checks": (job_result or {}).get("checks", []),
            "parse_warnings": (job_result or {}).get("limitations", []),
            "ocr_pages": (job_result or {}).get("ocr_pages", []),
            "assessment_error": (job_result or {}).get("assessment_error"),
        }
        if job
        else None,
        "history": [review_fields(r) for r in reviews],
    }


@router.post("/api/v1/submissions/{ident}/assessment/correct")
def correct(
    ident: str,
    body: CorrectInput,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    sub = get_sub(session, user, ident, owner=True)
    if sub.kind not in ASSESSMENT_KINDS or not sub.task_id:
        error(422, "材料类别不支持成绩核对")
    task = commands.lock_assessment_task(session, sub.task_id)
    old, idem = cast(
        tuple[dict[str, Any] | None, Any],
        replay(session, request, user, body.model_dump()),
    )
    if old is not None:
        return old
    result = commands.correct_assessment(
        session, user, task, sub, body.version_id, body.expected_lock_version
    )
    return finish(session, idem, result)


@router.post("/api/v1/submissions/{ident}/assessment")
def confirm(
    ident: str,
    body: ConfirmInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
) -> dict[str, Any]:
    commands.assessment_reviewer(session, user, ident)
    old, idem = cast(
        tuple[dict[str, Any] | None, Any],
        replay(session, request, user, body.model_dump()),
    )
    if old is not None:
        return old
    return finish(
        session, idem, commands.confirm_assessment(session, user, ident, body)
    )


def publication_authorized(session: Session, user: User, task: Task) -> bool:
    return (
        user.role == "teacher"
        and task.reviewer_id == user.id
        and supervises_batch(session, user, task)
    )


def supervises_batch(session: Session, user: User, task: Task) -> bool:
    outside_scope = session.scalar(
        select(Assignment.id)
        .where(
            Assignment.task_id == task.id,
            Assignment.student_id.not_in(supervised_students(user)),
        )
        .limit(1)
    )
    return outside_scope is None


def task_rows(
    task_id: str,
    user: User,
    session: Session,
    *,
    include_triage: bool = True,
) -> tuple[dict[str, Any], list[BatchConfirmItem] | None]:
    task = session.get(Task, task_id)
    if not task:
        error(404, "评审任务不存在")
    task_requirements = cast(dict[str, Any], task.requirements)
    if task_requirements.get("kind") not in ASSESSMENT_KINDS:
        error(404, "评审任务不存在")
    # Teachers can see assignments before submission, but only submitted materials.
    visible_submission = and_(
        Submission.task_id == Assignment.task_id,
        Submission.student_id == Assignment.student_id,
    )
    if user.role == "student":
        visible_students = Assignment.student_id == user.id
    elif user.role in ("teacher", "manager"):
        visible_students = Assignment.student_id.in_(supervised_students(user))
        visible_submission = and_(
            visible_submission, Submission.current_version_id.is_not(None)
        )
    else:
        error(404, "评审任务不在授权范围")
    # A managed archive correction retains its previous effective grade until rearchival.
    managed_correction = (
        select(Correction.id)
        .where(
            Correction.submission_id == Submission.id,
            Correction.status == "opened",
        )
        .exists()
    )
    version_id = case(
        (
            managed_correction,
            func.coalesce(Archive.version_id, Submission.current_version_id),
        ),
        else_=Submission.current_version_id,
    )
    query = (
        select(
            User.id,
            User.name,
            User.username,
            StudentProfile.number,
            Submission,
            Version,
            AssessmentReview,
        )
        .select_from(Assignment)
        .join(User, User.id == Assignment.student_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .outerjoin(Submission, visible_submission)
        .outerjoin(Archive, Archive.id == Submission.effective_archive_id)
        .outerjoin(Version, Version.id == version_id)
        .outerjoin(AssessmentReview, AssessmentReview.version_id == Version.id)
        .where(
            Assignment.task_id == task_id,
            visible_students,
        )
    )
    rows: list[dict[str, Any]] = []
    revisions: dict[str, tuple[object, ...]] = {}
    for (
        sid,
        name,
        username,
        number,
        sub,
        effective_version,
        review,
    ) in session.execute(query):
        result: dict[str, Any] | None = (
            cast(dict[str, Any], review.result)
            if review and review.conclusion != "returned"
            else None
        )
        effective_snapshot = (
            cast(dict[str, Any], effective_version.snapshot)
            if effective_version
            else None
        )
        row: dict[str, Any] = {
            "student_id": sid,
            "name": name,
            "number": number or username,
            "submission_id": sub.id if sub else None,
            "version_id": effective_version.id if effective_version else None,
            "rule_version": (
                effective_snapshot["requirements"]["version"]
                if effective_snapshot
                else task_requirements["version"]
            ),
            "status": sub.status if sub else "not_submitted",
            "conclusion": review.conclusion if review else None,
            "result": result,
            "total": result.get("total") if result else None,
            "rank": review.published_rank if task.published_at and review else None,
        }
        if include_triage:
            current_version = None
            if sub and sub.current_version_id:
                current_version = (
                    effective_version
                    if effective_version
                    and effective_version.id == sub.current_version_id
                    else session.get(Version, sub.current_version_id)
                )
            row.update(
                row_triage_fields(
                    session, user, sub, effective_version, current_version
                )
            )
            if sub and effective_version:
                revisions[sub.id] = (
                    effective_version.id,
                    sub.lock_version,
                    sub.status,
                    row["suggestion_id"],
                    row["suggested_total"],
                    review.id if review else None,
                    result,
                )
        rows.append(row)
    if not rows:
        error(404, "评审任务不在授权范围")
    rows.sort(key=lambda r: (r["total"] is None, -(r["total"] or 0), r["number"]))
    if (
        not task.published_at
        and user.role != "student"
        and task_requirements["kind"] == "scholarship"
    ):
        previous, rank = None, 0
        for index, row in enumerate(rows, 1):
            if row["total"] is None:
                continue
            if row["total"] != previous:
                rank = index
            row["rank"], previous = rank, row["total"]
    items = None
    block_reason = None
    snapshot = None
    if include_triage and publication_authorized(session, user, task):
        decision = publication_items(session, task, rows)
        if isinstance(decision, str):
            block_reason = decision
        else:
            items = decision
            payload = json.dumps([task.id, revisions], sort_keys=True)
            snapshot = hashlib.sha256(payload.encode()).hexdigest()
    return {
        **publication_fields(task),
        "can_publish": snapshot is not None,
        "unsubmitted_count": sum(row["version_id"] is None for row in rows),
        "publication_block_reason": block_reason,
        "publication_snapshot": snapshot,
        "task_id": task.id,
        "title": task.title,
        "kind": task_requirements["kind"],
        "rule_version": task_requirements["version"],
        "rows": rows,
        "scope_note": "仅统计当前账号有权限且教师已核定的本任务结果；未评审不按0分；同分并列。",
    }, items


@router.get("/api/v1/assessment-tasks/{task_id}/results")
def results(
    task_id: str,
    response: Response,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    """返回成绩、尚未提交人数 unsubmitted_count 及暂缓发布原因 publication_block_reason。"""
    report, _ = task_rows(task_id, user, session)
    if report["can_publish"]:
        # Older pages post only the note. Scope their snapshot to this task.
        response.set_cookie(
            "publication_snapshot",
            report["publication_snapshot"],
            path=f"/api/v1/assessment-tasks/{task_id}/publish",
            httponly=True,
            samesite="strict",
        )
    return report


@router.patch("/api/v1/assessment-tasks/{task_id}")
def update_review_deadline(
    task_id: str,
    body: ReviewDeadlineInput,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    task = commands.lock_assessment_task(session, task_id)
    creator = user.role == "manager" and task.created_by == user.id
    reviewer = user.role == "teacher" and task.reviewer_id == user.id
    if not (creator or reviewer) or not supervises_batch(session, user, task):
        error(403, "仅对全批学生有指导权限的任务创建人或指定复核教师可修改核对截止时间")
    old, idem = cast(
        tuple[dict[str, Any] | None, Any],
        replay(session, request, user, body.model_dump(mode="json")),
    )
    if old is not None:
        return old
    if task.published_at:
        error(409, "成绩已发布，不能再修改核对截止时间")
    task.review_deadline = validated_review_deadline(
        body.review_deadline, datetime.fromisoformat(task.deadline)
    )
    audit(session, user, "assessment.review_deadline_updated", task_id)
    return finish(session, idem, {"task_id": task.id, **publication_fields(task)})


@router.post("/api/v1/assessment-tasks/{task_id}/publish")
def publish(
    task_id: str,
    body: PublishInput,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    task = commands.lock_assessment_task(session, task_id)
    if not publication_authorized(session, user, task):
        error(403, "仅对全批学生有指导权限的指定复核教师可发布成绩")
    old, idem = cast(
        tuple[dict[str, Any] | None, Any],
        replay(session, request, user, body.model_dump(exclude_none=True)),
    )
    if old is not None:
        return old
    if not task.published_at:
        report, items = task_rows(task_id, user, session)
        if items is None:
            error(409, report["publication_block_reason"])
        expected = body.publication_snapshot
        if expected is None:
            expected = request.cookies.get("publication_snapshot")
        if expected is None:
            # Direct callers can still publish first submissions without a prior GET.
            changed = (
                session.scalar(
                    select(Version.id)
                    .join(Submission, Submission.current_version_id == Version.id)
                    .where(Submission.task_id == task.id, Version.number > 1)
                    .limit(1)
                )
                is not None
            )
        else:
            changed = expected != report["publication_snapshot"]
        if changed:
            error(409, "申报或评分已变化，请刷新名单并重新核对后再发布")
        for start in range(0, len(items), 200):
            batch = BatchConfirmInput(
                items=items[start : start + 200],
                note=body.publish_note or "批次发布核定",
            )
            confirm_batch(session, user, task_id, batch)
        session.flush()
        final_report, _ = task_rows(task_id, user, session, include_triage=False)
        for row in final_report["rows"]:
            if row["rank"] is not None:
                session.execute(
                    update(AssessmentReview)
                    .where(AssessmentReview.version_id == row["version_id"])
                    .values(published_rank=row["rank"])
                )
        task.publication_status = "published"
        task.published_at = now()
        task.publish_note = body.publish_note
        audit(session, user, "assessment.published", task_id)
    return finish(session, idem, {"task_id": task.id, **publication_fields(task)})


@router.post("/api/v1/assessment-tasks/{task_id}/confirm-batch")
def confirm_task_batch(
    task_id: str,
    body: BatchConfirmInput,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, Any]:
    authorize_batch(session, user, task_id, body)
    old, idem = cast(
        tuple[dict[str, Any] | None, Any],
        replay(session, request, user, body.model_dump()),
    )
    if old is not None:
        return old
    return finish(session, idem, confirm_batch(session, user, task_id, body))


@router.get("/api/v1/assessment-tasks/{task_id}/export")
def export(task_id: str, user=Depends(authenticated), session=Depends(get_session)):
    report, _ = task_rows(task_id, user, session, include_triage=False)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    scholarship = report["kind"] == "scholarship"
    labels = (
        [v[0] for v in SCORE_FIELDS.values()]
        if scholarship
        else [
            f"{n}-{s}"
            for n in DIMENSIONS
            for s in ("信息40", "目标60", "分项100", "权重%", "依据", "建议")
        ]
    )
    writer.writerow(
        [
            "任务",
            "规则版本",
            "学号",
            "姓名",
            "授权范围内排名",
            "状态",
            "结论",
            *labels,
            "总分100",
            "提交版本",
        ]
    )

    def safe(value):
        text = str(value if value is not None else "")
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text

    for row in report["rows"]:
        result: dict[str, Any] = row["result"] or {}
        scores: dict[str, Any] = result.get("scores") or {}
        dimensions: list[dict[str, Any]] = result.get("dimensions") or []
        empty_dim: dict[str, Any] = {}
        details: list[Any] = (
            [scores.get(k) for k in SCORE_FIELDS]
            if scholarship
            else [
                d.get(k)
                for name in DIMENSIONS
                for d in [next((x for x in dimensions if x["name"] == name), empty_dim)]
                for k in (
                    "information",
                    "target",
                    "score",
                    "weight",
                    "basis",
                    "suggestion",
                )
            ]
        )
        row_values: list[Any] = [
            report["title"],
            row["rule_version"],
            row["number"],
            row["name"],
            row["rank"],
            row["status"],
            row["conclusion"],
            *details,
            row["total"],
            row["version_id"],
        ]
        writer.writerow([safe(x) for x in row_values])
    audit(session, user, "assessment.export", task_id)
    session.commit()
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="assessment-results.csv"'
        },
    )
