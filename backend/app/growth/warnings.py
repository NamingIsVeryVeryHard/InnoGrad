import hashlib
from datetime import date, datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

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
from ..db import (
    AIJob,
    Assignment,
    GrowthEntry,
    Submission,
    Task,
    User,
    WarningAction,
    uid,
)
from ..submissions.annual import enabled as annual_routing_enabled
from ..submissions.queries import latest_job_ids
from ..submissions.review import assess

router = APIRouter()


def warning_candidates(session, student_ids, instant=None):
    instant = instant or datetime.now(timezone.utc)
    results = []

    def emit(
        sid, kind, obj, revision, title, description, severity, source_type, source_id
    ):
        key = hashlib.sha256(f"{sid}|{kind}|{obj}|{revision}".encode()).hexdigest()
        results.append(
            dict(
                id=key,
                student=sid,
                kind=kind,
                title=title,
                text=description,
                severity=severity,
                source_type=source_type,
                source_id=source_id,
                rule_version="growth-alerts-1",
                status="open",
                active=True,
            )
        )

    assignments = session.execute(
        select(Assignment, Task)
        .join(Task, Assignment.task_id == Task.id)
        .where(Assignment.student_id.in_(student_ids))
    ).all()
    scope = select(
        Submission.id,
        Submission.current_version_id,
        Submission.kind,
        Submission.student_id,
        Submission.task_id,
        Submission.status,
    ).where(Submission.student_id.in_(student_ids))
    subs = session.execute(scope).all()
    submitted = {(s.student_id, s.task_id) for s in subs if s.current_version_id}
    pending = scope.where(Submission.status == "pending_review").cte("pending")
    latest = latest_job_ids(pending)
    jobs = {
        job.submission_id: job
        for job in session.scalars(
            select(AIJob)
            .join(latest, latest.c.id == AIJob.id)
            .where(latest.c.rank == 1)
        )
    }
    for assignment, task in assignments:
        if (assignment.student_id, task.id) in submitted:
            continue
        deadline = datetime.fromisoformat(task.deadline)
        days = (deadline - instant).total_seconds() / 86400
        if days < 0:
            emit(
                assignment.student_id,
                "overdue",
                task.id,
                task.deadline,
                "年度材料已逾期",
                f"任务「{task.title}」截止后仍未正式提交。请确认材料准备情况并安排支持。",
                "high",
                "task",
                task.id,
            )
        elif days <= 7:
            emit(
                assignment.student_id,
                "due_soon",
                task.id,
                task.deadline,
                "培养任务即将截止",
                f"任务「{task.title}」将在 7 天内截止，当前尚无正式提交。",
                "medium",
                "task",
                task.id,
            )
    for sub in subs:
        if sub.status == "returned":
            emit(
                sub.student_id,
                "returned",
                sub.id,
                sub.current_version_id,
                "材料需要补充",
                "材料已退回或重开，请根据处理意见补充后重新提交。",
                "medium",
                "submission",
                sub.id,
            )
        if sub.status == "pending_review":
            job = jobs.get(sub.id)
            if job is None:
                continue
            # 年度分流已经给具体处理人派单，成长提醒无需再要求教师复核整份报告。
            if annual_routing_enabled(sub, job.input_pack.get("snapshot", {}), job):
                continue
            outcome, reason = assess(job)
            if outcome == "exception":
                emit(
                    sub.student_id,
                    "agent_exception",
                    sub.id,
                    job.id,
                    "审核异常待核验",
                    reason + "。请查看审核报告与原件，记录下一步处理。",
                    "high",
                    "submission",
                    sub.id,
                )
    today = instant.astimezone(ZoneInfo("Asia/Shanghai")).date()
    for entry in session.scalars(
        select(GrowthEntry).where(
            GrowthEntry.student_id.in_(student_ids),
            GrowthEntry.kind.in_(["goal", "milestone"]),
            GrowthEntry.status == "planned",
        )
    ):
        if entry.due_date and date.fromisoformat(entry.due_date) < today:
            emit(
                entry.student_id,
                "goal_overdue",
                entry.id,
                entry.due_date,
                "研究计划需要跟进",
                f"计划「{entry.title}」已到约定日期，尚未记录完成。请确认进展或调整安排。",
                "medium",
                "growth",
                entry.id,
            )
    return results


def warnings_for(session, user, instant=None):
    ids = scope_ids(session, user)
    candidates = {w["id"]: w for w in warning_candidates(session, ids, instant)}
    history = {}
    for a in session.scalars(
        select(WarningAction)
        .where(WarningAction.student_id.in_(ids))
        .order_by(WarningAction.created_at, WarningAction.id)
    ):
        history.setdefault(a.warning_key, []).append(a)
    output = []
    for key in candidates.keys() | history.keys():
        actions = history.get(key, [])
        item = (
            dict(candidates[key])
            if key in candidates
            else {**actions[-1].payload, "active": False}
        )
        item.update(
            status=actions[-1].status
            if actions and item["active"]
            else "open"
            if item["active"]
            else "cleared",
            revision=actions[-1].id if actions else "",
            note=actions[-1].note if actions else "",
            history=[
                dict(
                    id=a.id,
                    status=a.status,
                    note=a.note,
                    actor=session.get(User, a.actor_id).name,
                    time=a.created_at,
                )
                for a in actions
            ],
        )
        output.append(item)
    return sorted(
        output,
        key=lambda w: (
            w["status"] not in ("open", "tracking"),
            w["severity"] != "high",
            w["title"],
            w["id"],
        ),
    )


class WarningInput(Input):
    expected_revision: str = ""
    status: Literal["tracking", "resolved", "dismissed"]
    note: str = Field(min_length=1, max_length=4000)


@router.get("/api/v1/warnings")
def warnings(user=Depends(authenticated), session=Depends(get_session)):
    return warnings_for(session, user)


@router.post("/api/v1/warnings/{ident}/actions")
def warning_action(
    ident: str,
    body: WarningInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if user.role not in ("teacher", "manager"):
        error(403, "预警处理由授权教师记录；学生可通过站内提醒反馈")
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    candidate = next((w for w in warnings_for(session, user) if w["id"] == ident), None)
    if not candidate or not candidate["active"]:
        error(404, "预警已消除或无权处理")
    # Serialize competing action writes on the student's row before re-reading revision.
    session.execute(
        update(User).where(User.id == candidate["student"]).values(enabled=User.enabled)
    )
    candidate = next(w for w in warnings_for(session, user) if w["id"] == ident)
    if candidate["revision"] != body.expected_revision:
        error(409, "跟进记录已变化，请刷新重试")
    row = WarningAction(
        id=uid(),
        warning_key=ident,
        student_id=candidate["student"],
        actor_id=user.id,
        status=body.status,
        note=body.note,
        payload={
            k: v
            for k, v in candidate.items()
            if k not in ("history", "revision", "note")
        },
    )
    session.add(row)
    audit(session, user, "warning." + body.status, row.id)
    return finish(session, idem, {"id": row.id})
