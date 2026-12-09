from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select, update

from ..access import (
    Input,
    audit,
    authenticated,
    error,
    finish,
    get_session,
    replay,
    scope_ids,
)
from ..db import Assignment, FollowUp, Task, now, uid

router = APIRouter()


class ReminderInput(Input):
    student_id: str
    task_id: str | None = None
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=4000)


class FollowInput(Input):
    note: str = Field(min_length=1, max_length=4000)
    status: Literal["open", "done"]
    expected_lock_version: int = Field(ge=0)


@router.get("/api/v1/alerts")
def alerts(user=Depends(authenticated), session=Depends(get_session)):
    rows = session.scalars(
        select(FollowUp)
        .where(FollowUp.student_id.in_(scope_ids(session, user)))
        .order_by(FollowUp.updated_at.desc())
    ).all()
    return [
        dict(
            id=r.id,
            student=r.student_id,
            task=r.task_id,
            title=r.title,
            text=r.text,
            note=r.note,
            status=r.status,
            lock_version=r.lock_version,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.post("/api/v1/alerts", status_code=201)
def remind(
    body: ReminderInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if user.role not in ("teacher", "manager") or body.student_id not in scope_ids(
        session, user
    ):
        error(403, "无权为此学生创建提醒")
    if body.task_id:
        t = session.get(Task, body.task_id)
        if (
            not t
            or user.id not in (t.reviewer_id, t.created_by)
            or not session.scalar(
                select(Assignment).where(
                    Assignment.task_id == t.id,
                    Assignment.student_id == body.student_id,
                )
            )
        ):
            error(404, "任务或学生分配不存在")
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    if body.task_id and session.scalar(
        select(FollowUp).where(
            FollowUp.task_id == body.task_id,
            FollowUp.student_id == body.student_id,
            FollowUp.status == "open",
        )
    ):
        error(409, "此任务已有待处理提醒")
    row = FollowUp(id=uid(), created_by=user.id, **body.model_dump())
    session.add(row)
    audit(session, user, "reminder.created", row.id)
    return finish(session, idem, {"id": row.id})


@router.patch("/api/v1/alerts/{ident}")
def follow(
    ident: str,
    body: FollowInput,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    row = session.get(FollowUp, ident)
    if not row or row.student_id not in scope_ids(session, user):
        error(404, "提醒不存在")
    changed = session.execute(
        update(FollowUp)
        .where(
            FollowUp.id == ident,
            FollowUp.lock_version == body.expected_lock_version,
        )
        .values(
            note=body.note,
            status=body.status,
            lock_version=body.expected_lock_version + 1,
            updated_at=now(),
        )
    )
    if not changed.rowcount:
        error(409, "跟进记录已变化，请刷新后重试")
    audit(session, user, "reminder.updated", row.id)
    session.commit()
    return {"ok": True}
