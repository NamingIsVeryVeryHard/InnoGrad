from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import update

from ..access import (
    Input,
    audit,
    authenticated,
    error,
    finish,
    get_session,
    replay,
    visible_student,
)
from ..db import Archive, GrowthEntry, Submission, Version, now, uid
from .overview import dashboard_data

router = APIRouter()


class EntryInput(Input):
    plan_id: str | None = Field(default=None, min_length=1, max_length=36)
    kind: Literal["goal", "milestone", "reflection", "feedback", "observation"]
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=6000)
    period: str = Field(min_length=1, max_length=80)
    dimension: (
        Literal[
            "goals", "training", "contribution", "education", "exchange", "practice"
        ]
        | None
    ) = None
    due_date: date | None = None
    source_submission_id: str | None = None
    source_field: str | None = None
    source_quote: str | None = Field(default=None, max_length=4000)


class CompleteInput(Input):
    expected_lock_version: int = Field(ge=0)
    status: Literal["planned", "done"]


class PlanInput(Input):
    expected_lock_version: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=6000)
    due_date: date | None = None


@router.get("/api/v1/students/{student_id}/growth")
def growth(
    student_id: str,
    period: str | None = None,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if not visible_student(session, user, student_id):
        error(404, "学生不存在或无权访问")
    return dashboard_data(session, user, student_id, period)


@router.post("/api/v1/students/{student_id}/growth", status_code=201)
def create_entry(
    student_id: str,
    body: EntryInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if not visible_student(session, user, student_id):
        error(404, "学生不存在或无权访问")
    if body.kind in ("feedback", "observation") and user.role not in (
        "teacher",
        "manager",
    ):
        error(403, "此类记录由授权教师创建")
    old, idem = replay(session, request, user, body.model_dump(mode="json"))
    if old is not None:
        return old
    if body.plan_id is not None:
        plan = session.get(GrowthEntry, body.plan_id)
        if (
            body.kind not in ("feedback", "reflection")
            or not plan
            or plan.student_id != student_id
            or plan.kind not in ("goal", "milestone")
            or plan.period != body.period
        ):
            error(422, "请选择该学生同一周期的研究目标或里程碑")
    source_version = None
    if body.source_submission_id:
        sub = session.get(Submission, body.source_submission_id)
        if not sub or sub.student_id != student_id or not sub.effective_archive_id:
            error(422, "只能关联本学生当前有效档案")
        archive = session.get(Archive, sub.effective_archive_id)
        source_version = session.get(Version, archive.version_id)
        value = source_version.snapshot["form"].get(body.source_field)
        if (
            not isinstance(value, str)
            or not body.source_quote
            or body.source_quote not in value
        ):
            error(422, "引用文字必须来自所选档案字段原文")
    elif body.source_field or body.source_quote:
        error(422, "请先选择来源材料")
    if body.kind == "observation" and (not source_version or not body.dimension):
        error(422, "材料观察需要维度和有效档案依据")
    row = GrowthEntry(
        plan_id=body.plan_id,
        id=uid(),
        student_id=student_id,
        created_by=user.id,
        kind=body.kind,
        title=body.title,
        body=body.body,
        period=body.period,
        dimension=body.dimension,
        due_date=body.due_date.isoformat() if body.due_date else None,
        source_version_id=source_version.id if source_version else None,
        source_field=body.source_field,
        source_quote=body.source_quote,
        status="planned" if body.kind in ("goal", "milestone") else "done",
    )
    session.add(row)
    audit(session, user, "growth." + body.kind, row.id)
    return finish(session, idem, {"id": row.id})


@router.patch("/api/v1/growth/{ident}")
def complete(
    ident: str,
    body: CompleteInput,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    row = session.get(GrowthEntry, ident)
    if not row or not visible_student(session, user, row.student_id):
        error(404, "记录不存在")
    if user.id not in (row.created_by, row.student_id) or row.kind not in (
        "goal",
        "milestone",
    ):
        error(403, "只能更新本人计划或自己的研究目标")
    changed = session.execute(
        update(GrowthEntry)
        .where(
            GrowthEntry.id == ident,
            GrowthEntry.lock_version == body.expected_lock_version,
        )
        .values(
            status=body.status,
            lock_version=body.expected_lock_version + 1,
            updated_at=now(),
        )
    )
    if not changed.rowcount:
        error(409, "记录已更新，请刷新重试")
    audit(session, user, "growth.status_updated", row.id)
    session.commit()
    return {"ok": True}


@router.patch("/api/v1/growth/{ident}/plan")
def revise_plan(
    ident: str,
    body: PlanInput,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    row = session.get(GrowthEntry, ident)
    if not row or not visible_student(session, user, row.student_id):
        error(404, "记录不存在")
    if user.id not in (row.created_by, row.student_id) or row.kind not in (
        "goal",
        "milestone",
    ):
        error(403, "只能调整本人创建或本人的研究计划")
    changed = session.execute(
        update(GrowthEntry)
        .where(
            GrowthEntry.id == ident,
            GrowthEntry.lock_version == body.expected_lock_version,
        )
        .values(
            title=body.title,
            body=body.body,
            due_date=body.due_date.isoformat() if body.due_date else None,
            lock_version=body.expected_lock_version + 1,
            updated_at=now(),
        )
    )
    if not changed.rowcount:
        error(409, "记录已更新，请刷新重试")
    audit(session, user, "growth.plan_revised", ident)
    session.commit()
    return {"ok": True}
