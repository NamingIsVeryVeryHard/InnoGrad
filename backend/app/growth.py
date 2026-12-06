"""Evidence-linked growth observations and scoped, actionable workflow warnings."""

from collections import defaultdict
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo
import hashlib
from typing import Literal
from fastapi import Depends, Request, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select, update
from .db import (
    Decision,
    Audit,
    File,
    PortraitSnapshot,
    User,
    Submission,
    Version,
    Archive,
    Task,
    Assignment,
    AIJob,
    GrowthEntry,
    WarningAction,
    uid,
    now,
)
from .submissions.forms import submission_display_title
from .submissions.queries import latest_job_ids
from .access import (
    relation,
    scope_ids,
    Input,
    get_session,
    authenticated,
    error,
    audit,
    replay,
    finish,
)
from fastapi import APIRouter
from .review import assess

DIMENSIONS = [
    ("goals", "年度目标", "研究计划、年度总结与下一阶段安排"),
    ("training", "科研训练", "论文研究与实验训练记录"),
    ("contribution", "课题与贡献", "本人承担的方法、实验和研究贡献"),
    ("education", "教育契合", "研究与教育问题、教学场景的联系"),
    ("exchange", "学术交流", "组会、报告、讲座及交流反思"),
    ("practice", "实践落地", "原型、系统、数据与应用验证"),
]


_ARCHIVE_DIM_FIELDS = {
    ("training", "competition"): "award_level",
    ("contribution", "competition"): "my_role",
    ("training", "paper"): "publication_status",
    ("contribution", "paper"): "contribution",
    ("contribution", "software_copyright"): "development_work",
    ("contribution", "research_project"): "stage_deliverables",
    ("practice", "software_copyright"): "software_name",
    ("practice", "research_project"): "project_name",
}


def _archive_dimension_field(key, source):
    form = source["form"]
    if key == "goals":
        if form.get("plan"):
            return "plan"
        return "summary" if source["kind"] == "annual" else None
    kind = source["kind"]
    if key == "exchange" and kind == "exchange":
        if form.get("participation_mode") in ("attend", "talk", "poster"):
            return (
                "presentation_title"
                if form.get("presentation_title")
                else "activity_name"
            )
        return None
    if key == "practice" and kind == "exchange":
        if form.get("participation_mode") == "practice_task":
            return "practice_task_description"
        return None
    return _ARCHIVE_DIM_FIELDS.get((key, kind))


def visible_student(session, user, student_id):
    student = session.get(User, student_id)
    if (
        student
        and student.role == "student"
        and (
            student_id == user.id
            or (
                user.role in ("manager", "teacher")
                and relation(session, user.id, student_id)
            )
        )
    ):
        return student
    return None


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


def serialize_entry(session, row):
    version = (
        session.get(Version, row.source_version_id) if row.source_version_id else None
    )
    sub = session.get(Submission, version.submission_id) if version else None
    archive = (
        session.get(Archive, sub.effective_archive_id)
        if sub and sub.effective_archive_id
        else None
    )
    return dict(
        id=row.id,
        student_id=row.student_id,
        created_by=row.created_by,
        author=session.get(User, row.created_by).name,
        kind=row.kind,
        title=row.title,
        body=row.body,
        period=row.period,
        dimension=row.dimension,
        due_date=row.due_date,
        status=row.status,
        lock_version=row.lock_version,
        created_at=row.created_at,
        updated_at=row.updated_at,
        source=dict(
            submission_id=sub.id,
            version_id=version.id,
            number=version.number,
            field=row.source_field,
            quote=row.source_quote,
            current=bool(archive and archive.version_id == version.id),
        )
        if version
        else None,
    )


def dashboard_data(session, user, student_id, period=None, *, warnings=None):
    entries = [
        serialize_entry(session, e)
        for e in session.scalars(
            select(GrowthEntry)
            .where(GrowthEntry.student_id == student_id)
            .order_by(GrowthEntry.created_at.desc(), GrowthEntry.id)
        )
    ]
    rows = session.execute(
        select(Submission, Archive, Version)
        .join(Archive, Submission.effective_archive_id == Archive.id)
        .join(Version, Archive.version_id == Version.id)
        .where(Submission.student_id == student_id)
    ).all()
    periods = {e["period"] for e in entries}
    periods.update(
        v.snapshot.get("period") for _, _, v in rows if v.snapshot.get("period")
    )
    periods.update(
        session.scalars(
            select(Task.period)
            .join(Assignment)
            .where(Assignment.student_id == student_id)
        )
    )
    selected_entries = [e for e in entries if not period or e["period"] == period]
    selected_rows = [
        r for r in rows if not period or r[2].snapshot.get("period") == period
    ]
    sources = []
    for sub, archive, version in selected_rows:
        sources.append(
            dict(
                submission_id=sub.id,
                archive_id=archive.id,
                version_id=version.id,
                number=version.number,
                kind=sub.kind,
                title=submission_display_title(sub.kind, version.snapshot["form"]),
                form=version.snapshot["form"],
                period=version.snapshot.get("period"),
                archived_at=archive.created_at,
                files=version.snapshot.get("file_ids", []),
                rule_version=version.snapshot["requirements"].get("version"),
            )
        )
    dimensions = []
    for key, label, description in DIMENSIONS:
        evidence = []
        for source in sources:
            form = source["form"]
            field = _archive_dimension_field(key, source)
            if field and form.get(field):
                evidence.append(
                    dict(
                        submission_id=source["submission_id"],
                        version_id=source["version_id"],
                        field=field,
                        quote=form[field],
                        title=source["title"],
                        origin="archive",
                    )
                )
        for entry in selected_entries:
            if (
                entry["dimension"] == key
                and entry["source"]
                and entry["source"]["current"]
            ):
                ref = entry["source"]
                evidence.append(
                    dict(
                        submission_id=ref["submission_id"],
                        version_id=ref["version_id"],
                        field=ref["field"],
                        quote=ref["quote"],
                        title=entry["title"],
                        origin="observation",
                    )
                )
        unique = {(e["version_id"], e["field"], e["quote"]): e for e in evidence}
        dimensions.append(
            dict(
                key=key,
                label=label,
                description=description,
                count=len(unique),
                score=None,
                evidence=list(unique.values()),
                status="有材料依据" if unique else "待关联材料",
            )
        )
    # Counts describe effective records grouped by their real archive month, not inferred ability growth.
    months = {}
    for source in sources:
        month = (
            datetime.fromisoformat(source["archived_at"])
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .strftime("%Y-%m")
        )
        bucket = months.setdefault(
            month,
            {
                "month": month,
                "paper": 0,
                "annual": 0,
                "software_copyright": 0,
                "research_project": 0,
                "competition": 0,
                "exchange": 0,
            },
        )
        bucket[source["kind"]] = bucket.get(source["kind"], 0) + 1
    visible_subs = session.scalars(
        select(Submission).where(Submission.student_id == student_id)
    ).all()
    if user.id != student_id:
        visible_subs = [s for s in visible_subs if s.current_version_id]
    if period:
        task_ids = set(session.scalars(select(Task.id).where(Task.period == period)))

        def in_period(sub):
            if sub.task_id in task_ids:
                return True
            if sub.kind == "annual":
                return False
            archive = (
                session.get(Archive, sub.effective_archive_id)
                if sub.effective_archive_id
                else None
            )
            version = (
                session.get(
                    Version, archive.version_id if archive else sub.current_version_id
                )
                if archive or sub.current_version_id
                else None
            )
            return bool(version and version.snapshot.get("period") == period)

        visible_subs = [s for s in visible_subs if in_period(s)]
    assignments = session.execute(
        select(Task, Assignment)
        .join(Assignment, Assignment.task_id == Task.id)
        .where(Assignment.student_id == student_id)
    ).all()
    if period:
        assignments = [r for r in assignments if r[0].period == period]
    return dict(
        student_id=student_id,
        period=period,
        periods=sorted(periods, reverse=True),
        sources=sources,
        entries=selected_entries,
        dimensions=dimensions,
        coverage=sum(d["count"] > 0 for d in dimensions),
        dimension_count=6,
        trend=sorted(months.values(), key=lambda m: m["month"]),
        counts=dict(
            materials=len(visible_subs),
            archives=len(sources),
            papers=sum(s["kind"] == "paper" for s in sources),
            annual=sum(s["kind"] == "annual" for s in sources),
            software_copyrights=sum(s["kind"] == "software_copyright" for s in sources),
            research_projects=sum(s["kind"] == "research_project" for s in sources),
            competitions=sum(s["kind"] == "competition" for s in sources),
            exchanges=sum(s["kind"] == "exchange" for s in sources),
            pending=sum(s.status == "pending_review" for s in visible_subs),
            returned=sum(s.status == "returned" for s in visible_subs),
            tasks=len(assignments),
        ),
        unassigned_period_count=sum(not v.snapshot.get("period") for _, _, v in rows),
        notice="六类方向用于材料观察，与历史八维初评分及隐性能力量表分开。显示实际来源数量，不计算能力分或排名。",
        warnings=warnings
        if warnings is not None
        else [w for w in warnings_for(session, user) if w["student"] == student_id],
    )


router = APIRouter()


class EntryInput(Input):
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


class WarningInput(Input):
    expected_revision: str = ""
    status: Literal["tracking", "resolved", "dismissed"]
    note: str = Field(min_length=1, max_length=4000)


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


@router.get("/api/v1/growth-overview")
def overview(
    period: str | None = None, user=Depends(authenticated), session=Depends(get_session)
):
    items = []
    by_student = defaultdict(list)
    for warning in warnings_for(session, user):
        by_student[warning["student"]].append(warning)
    for sid in scope_ids(session, user):
        person = session.get(User, sid)
        if not person or person.role != "student":
            continue
        data = dashboard_data(session, user, sid, period, warnings=by_student[sid])
        items.append(
            dict(
                student_id=sid,
                name=person.name,
                counts=data["counts"],
                coverage=data["coverage"],
                dimensions=[
                    dict(key=d["key"], label=d["label"], count=d["count"], score=None)
                    for d in data["dimensions"]
                ],
                warnings=sum(
                    w["status"] in ("open", "tracking") for w in data["warnings"]
                ),
            )
        )
    return {
        "items": items,
        "dimensions": [dict(key=k, label=l) for k, l, _ in DIMENSIONS],
        "notice": "展示授权范围内的材料依据数量，不计算能力均分、排名或把缺失记录填成零分。",
    }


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


from .db import FollowUp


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


RULE_VERSION = "archive-facts-1"
FIELDS = {
    "paper": (
        "title",
        "publication_status",
        "submission_date",
        "acceptance_date",
        "publication_date",
        "contribution",
    ),
    "annual": ("summary", "plan"),
    "midterm": ("summary", "plan", "grade_stage"),
    "scholarship": ("summary", "research_application", "student_service"),
    "software_copyright": (
        "software_name",
        "version",
        "copyright_holders",
        "development_work",
        "registration_status",
        "registration_number",
        "registration_date",
    ),
    "research_project": (
        "project_name",
        "student_role",
        "role_description",
        "stage_deliverables",
        "completion_date",
        "linked_artifacts",
    ),
    "competition": (
        "competition_name",
        "organizer",
        "award_level",
        "award_date",
        "team_members",
        "team_size",
        "my_role",
        "proof_mode",
        "publicity_url",
        "description",
    ),
    "exchange": (
        "activity_name",
        "activity_date",
        "end_date",
        "participation_mode",
        "location_or_organizer",
        "presentation_title",
        "practice_task_description",
        "participation_summary",
        "reference_url",
    ),
}


def build_guidance(records):
    """Build the PR20 history/guidance shape from immutable portrait records.

    This deliberately reports evidence and plans only. It does not infer ability
    scores or mark a plan complete without a current annual record.
    """
    ordered = sorted(
        records, key=lambda r: (r.get("period") or "", r.get("archived_at") or "")
    )
    history, goals, reviews = [], [], []
    for record in ordered:
        source = {
            "archive_id": record["archive_id"],
            "version_id": record["version_id"],
        }
        summary = next(
            (f["value"] for f in record.get("facts", []) if f["field"] == "summary"),
            None,
        )
        if summary:
            history.append(
                {"period": record.get("period"), "summary": summary, "source": source}
            )
            previous = goals[-1] if goals else None
            plan = next(
                (f["value"] for f in record.get("facts", []) if f["field"] == "plan"),
                None,
            )
            if plan:
                goal = {
                    "text": plan,
                    "period": record.get("period"),
                    "status": "current",
                    "source": source,
                }
                if previous and previous["text"] == plan:
                    reviews.append(
                        {
                            "goal": plan,
                            "status": "plan_repeated",
                            "prior_period": previous["period"],
                            "source": source,
                        }
                    )
                goals.append(goal)
    current = history[-1] if history else None
    guidance = []
    if current:
        guidance.append(
            {
                "action": "继续记录研究计划的执行结果",
                "why": "当前画像只有材料证据，不能从计划推断完成情况",
                "completion_evidence": "下一份年度报告中的结果、数据或产出",
                "source": current["source"],
            }
        )
    return {
        "schema_version": "pr20-portrait-guidance-1",
        "history": history,
        "current_focus": current,
        "goals": goals,
        "plan_reviews": reviews,
        "guidance": guidance,
        "ability_assessment": "待评价",
        "notice": "建议来自已归档证据与计划记录；未生成能力分数或资格结论。",
    }


def ensure_snapshot(session, archive, sub):
    existing = session.scalar(
        select(PortraitSnapshot).where(PortraitSnapshot.archive_id == archive.id)
    )
    if existing:
        return existing
    version = session.get(Version, archive.version_id)
    decision = session.get(Decision, archive.decision_id)
    if (
        not version
        or version.submission_id != sub.id
        or not decision
        or decision.outcome != "approved"
    ):
        raise ValueError("Portrait requires an approved archive")
    facts = []
    for field in FIELDS[sub.kind]:
        value = version.snapshot["form"].get(field)
        if value:
            facts.append(
                {
                    "field": field,
                    "value": value,
                    "source": {"version_id": version.id, "pointer": "/form/" + field},
                    "verification": "simulated_approved_submission"
                    if version.snapshot.get("simulation")
                    else "agent_approved_submission"
                    if decision.actor_type == "agent"
                    else "human_approved_submission",
                }
            )
    ids = version.snapshot["file_ids"]
    files_by_id = (
        {row.id: row for row in session.scalars(select(File).where(File.id.in_(ids)))}
        if ids
        else {}
    )
    files = [
        {
            "file_id": fid,
            "name": files_by_id[fid].name,
            "sha256": files_by_id[fid].sha256,
        }
        for fid in ids
    ]
    row = PortraitSnapshot(
        archive_id=archive.id,
        rule_version=RULE_VERSION,
        payload={
            "simulation": bool(version.snapshot.get("simulation")),
            "submission_id": sub.id,
            "version_id": version.id,
            "version_number": version.number,
            "kind": sub.kind,
            "period": version.snapshot.get("period"),
            "requirements": version.snapshot["requirements"],
            "decision_id": decision.id,
            "review_actor_type": decision.actor_type,
            "ai_job_id": decision.ai_job_id,
            "reviewed_at": decision.created_at,
            "facts": facts,
            "files": files,
            "inferences": [],
            "ability_assessment": "待评价",
            "limitation": "记录来自审核通过的提交表单，审核主体与报告已留痕；不代表逐字段独立核真，不计算能力分或资格结论。",
        },
    )
    session.add(row)
    session.flush()
    session.add(
        Audit(
            actor_id=decision.reviewer_id,
            action="portrait.snapshot_created",
            object_id=row.id,
        )
    )
    return row


@router.get("/api/v1/students/{student_id}/portrait")
def portrait(
    student_id: str, user=Depends(authenticated), session=Depends(get_session)
):
    student = visible_student(session, user, student_id)
    if not student:
        error(404, "学生不存在或无权访问")
    rows = session.execute(
        select(Submission, Archive, PortraitSnapshot)
        .join(Archive, Submission.effective_archive_id == Archive.id)
        .outerjoin(PortraitSnapshot, PortraitSnapshot.archive_id == Archive.id)
        .where(Submission.student_id == student_id)
        .order_by(Archive.created_at, Archive.id)
    ).all()
    records = [
        {
            "archive_id": archive.id,
            "archived_at": archive.created_at,
            "snapshot_id": snap.id,
            "rule_version": snap.rule_version,
            **snap.payload,
        }
        for sub, archive, snap in rows
        if snap
    ]
    return JSONResponse(
        {
            "student_id": student_id,
            "student_name": student.name,
            "basis": "current_effective_archives",
            "records": records,
            "pending_snapshot_count": sum(snap is None for _, _, snap in rows),
            "counts": {
                "paper_records": sum(r["kind"] == "paper" for r in records),
                "annual_records": sum(r["kind"] == "annual" for r in records),
                "software_copyright_records": sum(
                    r["kind"] == "software_copyright" for r in records
                ),
                "research_project_records": sum(
                    r["kind"] == "research_project" for r in records
                ),
                "competition_records": sum(r["kind"] == "competition" for r in records),
                "exchange_records": sum(r["kind"] == "exchange" for r in records),
            },
            "ability_assessment": "待评价",
            "inferences": [],
            "notice": "只统计当前有效申报记录，尚未实现成果主档去重；不代表论文总数、能力得分或学校资格认定。",
        },
        headers={"Cache-Control": "no-store"},
    )


def student_guidance(session, student_id):
    rows = session.execute(
        select(Submission, Archive, PortraitSnapshot)
        .join(Archive, Submission.effective_archive_id == Archive.id)
        .join(PortraitSnapshot, PortraitSnapshot.archive_id == Archive.id)
        .where(Submission.student_id == student_id)
    ).all()
    records = [
        {
            "archive_id": archive.id,
            "archived_at": archive.created_at,
            **snap.payload,
        }
        for _, archive, snap in rows
    ]
    return build_guidance(records)


@router.get("/api/v1/students/{student_id}/portrait/guidance")
def portrait_guidance(
    student_id: str, user=Depends(authenticated), session=Depends(get_session)
):
    if not visible_student(session, user, student_id):
        error(404, "学生不存在或无权访问")
    guidance = student_guidance(session, student_id)
    guidance["warnings"] = [
        w for w in warnings_for(session, user) if w["student"] == student_id
    ]
    return JSONResponse(
        {"student_id": student_id, **guidance},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/v1/students/{student_id}/portrait/compare")
def portrait_compare(
    student_id: str,
    from_period: str,
    to_period: str,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if not visible_student(session, user, student_id):
        error(404, "学生不存在或无权访问")
    guidance = student_guidance(session, student_id)
    by_period = {item["period"]: item for item in guidance["history"]}
    before, after = by_period.get(from_period), by_period.get(to_period)
    if not before or not after:
        raise HTTPException(404, "指定学年没有已归档画像")
    return JSONResponse(
        {
            "student_id": student_id,
            "from": before,
            "to": after,
            "warnings": [
                w for w in warnings_for(session, user) if w["student"] == student_id
            ],
            "changed": before.get("summary") != after.get("summary"),
            "notice": "比较基于两个学年的已归档原文和来源，不代表能力变化或排名。",
        },
        headers={"Cache-Control": "no-store"},
    )
