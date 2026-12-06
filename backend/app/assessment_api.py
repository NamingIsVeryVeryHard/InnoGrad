"""Scoped assessment suggestions, teacher confirmations and task results."""

import csv
import io
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy import and_, func, select

from .access import (
    Input,
    audit,
    authenticated,
    error,
    finish,
    get_session,
    get_sub,
    replay,
    supervised_students,
)
from .annual_assessment import DIMENSIONS, PROFILE_NAMES, PROFILES
from .assessment_rules import ASSESSMENT_KINDS, SCORE_FIELDS
from .db import (
    Archive,
    AssessmentReview,
    Assignment,
    StudentProfile,
    Submission,
    Task,
    User,
    Version,
)
from .submissions import commands
from .submissions.queries import assessment_job_status, latest_suggestion

router = APIRouter()


class DimensionInput(Input):
    name: str
    information: float = Field(ge=0, le=40, allow_inf_nan=False)
    target: float = Field(ge=0, le=60, allow_inf_nan=False)
    target_status: Literal[
        "达标", "部分达标", "未达标", "待核验", "未体现", "信息不足"
    ] = "待核验"
    basis: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(default="", max_length=2000)


class ConfirmInput(Input):
    version_id: str
    expected_lock_version: int = Field(ge=0)
    outcome: Literal["approved", "returned"]
    scores: dict[str, float] = Field(default_factory=dict)
    dimensions: list[DimensionInput] = Field(default_factory=list, max_length=8)
    note: str = Field(min_length=1, max_length=5000)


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


@router.get("/api/v1/submissions/{ident}/assessment")
def assessment(ident: str, user=Depends(authenticated), session=Depends(get_session)):
    sub = get_sub(session, user, ident)
    if sub.kind not in ASSESSMENT_KINDS:
        error(422, "此材料不属于奖学金或中期考核")
    version = (
        session.get(Version, sub.current_version_id) if sub.current_version_id else None
    )
    result, job = latest_suggestion(session, sub, version) if version else (None, None)
    reviews = session.scalars(
        select(AssessmentReview)
        .join(Version)
        .where(Version.submission_id == sub.id)
        .order_by(AssessmentReview.created_at)
    ).all()
    return {
        "submission_id": sub.id,
        "version_id": sub.current_version_id,
        "rules": version.snapshot["requirements"]
        if version
        else session.get(Task, sub.task_id).requirements,
        "suggestion": result,
        "can_review": bool(
            sub.status == "pending_review"
            and user.role == "teacher"
            and sub.reviewer_id == user.id
        ),
        "agent": {
            "id": job.id,
            "status": assessment_job_status(job),
            "mode": job.config.get("mode"),
            "model": job.config.get("model"),
            "error": job.error,
            "progress": (job.result or {}).get("progress"),
            "checks": (job.result or {}).get("checks", []),
            "parse_warnings": (job.result or {}).get("limitations", []),
            "ocr_pages": (job.result or {}).get("ocr_pages", []),
            "assessment_error": (job.result or {}).get("assessment_error"),
        }
        if job
        else None,
        "history": [
            {
                "version_id": r.version_id,
                "conclusion": r.conclusion,
                "result": r.result,
                "note": r.note,
                "created_at": r.created_at,
            }
            for r in reviews
        ],
    }


@router.post("/api/v1/submissions/{ident}/assessment")
def confirm(
    ident: str,
    body: ConfirmInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    commands.assessment_reviewer(session, user, ident)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    return finish(
        session, idem, commands.confirm_assessment(session, user, ident, body)
    )


def task_rows(task_id, user, session):
    task = session.get(Task, task_id)
    if not task or task.requirements.get("kind") not in ASSESSMENT_KINDS:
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
    version_id = func.coalesce(Archive.version_id, Submission.current_version_id)
    query = (
        select(
            User.id,
            User.name,
            User.username,
            StudentProfile.number,
            Submission.id,
            Submission.status,
            Version.id,
            Version.snapshot["requirements"]["version"].as_string(),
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
    rows = []
    for (
        sid,
        name,
        username,
        number,
        sub_id,
        status,
        vid,
        rule_version,
        review,
    ) in session.execute(query):
        result = review.result if review and review.conclusion != "returned" else None
        rows.append(
            {
                "student_id": sid,
                "name": name,
                "number": number or username,
                "submission_id": sub_id,
                "version_id": vid,
                "rule_version": rule_version or task.requirements["version"],
                "status": status or "not_submitted",
                "conclusion": review.conclusion if review else None,
                "result": result,
                "total": result.get("total") if result else None,
                "rank": None,
            }
        )
    if not rows:
        error(404, "评审任务不在授权范围")
    rows.sort(key=lambda r: (r["total"] is None, -(r["total"] or 0), r["number"]))
    if user.role != "student" and task.requirements["kind"] == "scholarship":
        previous, rank = None, 0
        for index, row in enumerate(rows, 1):
            if row["total"] is None:
                continue
            if row["total"] != previous:
                rank = index
            row["rank"], previous = rank, row["total"]
    return {
        "task_id": task.id,
        "title": task.title,
        "kind": task.requirements["kind"],
        "rule_version": task.requirements["version"],
        "rows": rows,
        "scope_note": "仅统计当前账号有权限且教师已核定的本任务结果；未评审不按0分；同分并列。",
    }


@router.get("/api/v1/assessment-tasks/{task_id}/results")
def results(task_id: str, user=Depends(authenticated), session=Depends(get_session)):
    return task_rows(task_id, user, session)


@router.get("/api/v1/assessment-tasks/{task_id}/export")
def export(task_id: str, user=Depends(authenticated), session=Depends(get_session)):
    report = task_rows(task_id, user, session)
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
        result = row["result"] or {}
        details = (
            [result.get("scores", {}).get(k) for k in SCORE_FIELDS]
            if scholarship
            else [
                d.get(k)
                for name in DIMENSIONS
                for d in [
                    next(
                        (x for x in result.get("dimensions", []) if x["name"] == name),
                        {},
                    )
                ]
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
        writer.writerow(
            [
                safe(x)
                for x in [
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
            ]
        )
    audit(session, user, "assessment.export", task_id)
    session.commit()
    return Response(
        "\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="assessment-results.csv"'
        },
    )
