"""Authenticated workspace features. No browser-owned business state."""

from typing import Literal, cast
from datetime import UTC, datetime
import secrets
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from .db import (
    User,
    StudentProfile,
    Supervision,
    RuleTemplate,
    StudentImport,
    Task,
    Assignment,
    uid,
    now,
)
from .assessments.annual import annual_requirements
from .assessments.batch import validated_review_deadline
from .assessments.rules import ASSESSMENT_KINDS, BUILTIN_RULES
from .intake.students import number_reserved, sync_legacy_student
from .submissions.references import ALL_ACHIEVEMENT_KINDS, AchievementKind, apply_reference_requirements
from .access import (
    active_supervision,
    Input,
    scope_ids,
    relation,
    get_session,
    authenticated,
    error,
    audit,
    replay,
    finish,
    password_hash,
)

DEFAULT_RULE = {
    "id": "annual-1",
    "title": "年度培养报告",
    "content": "填写研究进展与下一阶段计划，并提交报告附件；由教师逐项复核。",
    "requirements": {
        "version": "annual-1",
        "required_fields": ["summary"],
        "attachment_required": True,
        "review_policy": "manual_all",
    },
    "date": "",
}


def teacher_ids(session, user):
    ids = scope_ids(session, user)
    return list(
        session.scalars(
            select(User.id)
            .join(Supervision, Supervision.teacher_id == User.id)
            .where(
                User.role == "teacher",
                User.enabled == 1,
                Supervision.student_id.in_(ids),
                active_supervision(),
            )
            .distinct()
        )
    )


router = APIRouter()


class StudentInput(Input):
    degree: Literal["博士", "硕士", "未标注"] = "未标注"
    name: str = Field(min_length=1, max_length=100)
    number: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    year: str = Field(min_length=1, max_length=30)
    major: str = Field(min_length=1, max_length=100)
    direction: str = Field(min_length=1, max_length=200)
    teacher_id: str


class ProfileInput(Input):
    degree: Literal["博士", "硕士", "未标注"] | None = None
    year: str = Field(min_length=1, max_length=30)
    major: str = Field(min_length=1, max_length=100)
    direction: str = Field(min_length=1, max_length=200)
    stage: str = Field(min_length=1, max_length=60)


class ImportInput(Input):
    rows: list[StudentInput] = Field(min_length=1, max_length=100)


class RuleInput(Input):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=10000)
    required_fields: list[Literal["title", "summary", "plan"]] = Field(
        min_length=1, max_length=3
    )


def manager(user):
    if user.role != "manager":
        error(403, "仅管理教师可执行此操作")


def validate_student(session: Session, user: User, row: dict[str, str]) -> None:
    if row["number"].startswith("__"):
        error(422, "此账号前缀保留给系统服务")
    if row["teacher_id"] not in teacher_ids(session, user):
        error(403, "导师不在当前管理范围内")
    if session.scalar(select(User.id).where(User.username == row["number"])) or number_reserved(session, row["number"]):
        error(409, "学号或账号已存在，请核对后重新导入")


def add_student(session: Session, user: User, row: dict[str, str]) -> dict[str, str]:
    validate_student(session, user, row)
    password = secrets.token_urlsafe(16)
    student = User(
        id=uid(),
        name=row["name"],
        username=row["number"],
        role="student",
        password_hash=password_hash(password),
    )
    session.add(student)
    session.flush()
    session.add(
        StudentProfile(
            user_id=student.id,
            degree=row.get("degree", "未标注"),
            **{k: row[k] for k in ("number", "year", "major", "direction")},
        )
    )
    for teacher in (user.id, row["teacher_id"]):
        session.add(
            Supervision(student_id=student.id, teacher_id=teacher, valid_from=now())
        )
    sync_legacy_student(session, student.id)
    audit(session, user, "student.created", student.id)
    return {
        "id": student.id,
        "username": student.username,
        "initial_password": password,
        "name": student.name,
    }


@router.get("/api/v1/students")
def students(user=Depends(authenticated), session=Depends(get_session)):
    rows = session.execute(
        select(User, StudentProfile)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .where(User.id.in_(scope_ids(session, user)), User.role == "student")
        .order_by(User.name)
    ).all()
    output = []
    for u, p in rows:
        teachers = session.scalars(
            select(User)
            .join(Supervision, Supervision.teacher_id == User.id)
            .where(
                Supervision.student_id == u.id,
                User.role == "teacher",
                active_supervision(),
            )
        ).all()
        output.append(
            dict(
                id=u.id,
                name=u.name,
                number=p.number if p else u.username,
                year=p.year if p else "待补录",
                degree=p.degree if p else "未标注",
                major=p.major if p else "待补录",
                direction=p.direction if p else "待补录",
                stage=p.stage if p else "待补录",
                teachers=[dict(id=t.id, name=t.name) for t in teachers],
            )
        )
    return output


@router.patch("/api/v1/students/{ident}/profile")
def edit_profile(
    ident: str,
    body: ProfileInput,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    manager(user)
    if ident not in scope_ids(session, user):
        error(404, "学生不存在或无权访问")
    student = session.get(User, ident)
    if not student or student.role != "student":
        error(404, "学生不存在")
    row = session.get(StudentProfile, ident)
    if not row:
        row = StudentProfile(
            user_id=ident,
            number=student.username,
            **body.model_dump(exclude_none=True),
        )
        session.add(row)
    else:
        for key, value in body.model_dump(exclude_none=True).items():
            setattr(row, key, value)
    sync_legacy_student(session, ident)
    audit(session, user, "student.profile_updated", ident)
    session.commit()
    return {"ok": True}


@router.post("/api/v1/students", status_code=201)
def create_student(
    body: StudentInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    manager(user)
    # Do not persist plaintext initial credentials in the idempotency table.
    row = add_student(session, user, body.model_dump())
    session.commit()
    return row


@router.post("/api/v1/student-imports", status_code=201)
def preview_import(
    body: ImportInput, user=Depends(authenticated), session=Depends(get_session)
):
    manager(user)
    rows = [r.model_dump() for r in body.rows]
    seen, checks = set(), []
    for row in rows:
        problem = ""
        try:
            validate_student(session, user, row)
        except Exception as exc:
            from fastapi import HTTPException

            if not isinstance(exc, HTTPException):
                raise
            problem = exc.detail
        if row["number"] in seen:
            problem = "本批学号重复"
        seen.add(row["number"])
        checks.append({"row": row, "error": problem})
    batch = StudentImport(id=uid(), created_by=user.id, rows=rows)
    session.add(batch)
    audit(session, user, "student_import.previewed", batch.id)
    session.commit()
    return {
        "id": batch.id,
        "checks": checks,
        "valid": not any(c["error"] for c in checks),
    }


@router.post("/api/v1/student-imports/{ident}/commit")
def commit_import(
    ident: str, user=Depends(authenticated), session=Depends(get_session)
):
    manager(user)
    batch = session.get(StudentImport, ident)
    if not batch or batch.created_by != user.id:
        error(404, "导入批次不存在")
    changed = session.execute(
        update(StudentImport)
        .where(StudentImport.id == ident, StudentImport.status == "preview")
        .values(status="committed")
    )
    if not changed.rowcount:
        error(409, "该批次已导入，不可重复提交")
    credentials = []
    for row in batch.rows:
        credentials.append(add_student(session, user, row))
        session.flush()
    audit(session, user, "student_import.committed", ident)
    session.commit()
    return {"created": credentials}


@router.get("/api/v1/rules")
def rules(user=Depends(authenticated), session=Depends(get_session)):
    rows = (
        session.scalars(
            select(RuleTemplate)
            .where(RuleTemplate.created_by == user.id)
            .order_by(RuleTemplate.created_at)
        ).all()
        if user.role == "manager"
        else []
    )
    return [DEFAULT_RULE, *BUILTIN_RULES] + [
        dict(
            id=r.id,
            title=r.title,
            content=r.content,
            requirements=r.requirements,
            date=r.created_at,
        )
        for r in rows
    ]


@router.post("/api/v1/rules", status_code=201)
def publish_rule(
    body: RuleInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    manager(user)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    ident = uid()
    required = list(dict.fromkeys(["summary"] + body.required_fields))
    row = RuleTemplate(
        id=ident,
        title=body.title,
        content=body.content,
        created_by=user.id,
        requirements={
            "version": ident,
            "required_fields": required,
            "attachment_required": True,
            "review_policy": "manual_all",
            "instructions": body.content,
        },
    )
    session.add(row)
    audit(session, user, "rule.published", ident)
    return finish(session, idem, {"id": ident})


class TaskInput(Input):
    title: str = Field(min_length=1, max_length=200)
    period: str = Field(min_length=1, max_length=80)
    deadline: datetime
    review_deadline: datetime | None = Field(
        default=None, description="奖学金或中期考核的核对截止时间，须包含时区，晚于当前时间且不早于提交截止时间"
    )
    reviewer_id: str
    student_ids: list[str] = Field(min_length=1, max_length=500)
    rule_id: str = "annual-1"
    assessment_profile: Literal["balanced", "evidence-strict", "early-stage", "graduation-stage"] = "balanced"
    required_credits: float | None = Field(default=None, ge=0, le=999, allow_inf_nan=False)
    reference_kinds: list[AchievementKind] | None = Field(
        default=None, min_length=1, max_length=len(ALL_ACHIEVEMENT_KINDS)
    )
    reference_start: str | None = None
    reference_end: str | None = None


@router.get("/api/v1/people")
def people(user=Depends(authenticated), session=Depends(get_session)):
    relations = session.scalars(
        select(Supervision).where(
            (Supervision.student_id == user.id) | (Supervision.teacher_id == user.id),
            active_supervision(),
        )
    ).all()
    ids = (
        {user.id}
        | {r.student_id for r in relations}
        | {r.teacher_id for r in relations}
    )
    if user.role == "manager":
        students = {r.student_id for r in relations if r.teacher_id == user.id}
        ids.update(
            session.scalars(
                select(Supervision.teacher_id).where(
                    Supervision.student_id.in_(students),
                    active_supervision(),
                )
            )
        )
    return [
        {"id": u.id, "name": u.name, "role": u.role}
        for u in session.scalars(select(User).where(User.id.in_(ids)))
    ]


@router.post("/api/v1/cultivation-tasks", status_code=201)
def create_task(
    body: TaskInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if user.role != "manager":
        error(403, "仅授权管理教师可发布任务")
    payload = body.model_dump(mode="json")
    if body.review_deadline is None:
        payload.pop("review_deadline")
    # Earlier tasks stored required_credits=null but had no reference fields.
    normalized = payload.copy()
    for field in ("reference_kinds", "reference_start", "reference_end"):
        if normalized[field] is None:
            del normalized[field]
    try:
        old, idem = replay(session, request, user, normalized)
    except HTTPException as exc:
        if exc.status_code != 409 or payload == normalized:
            raise
        # Also recognize receipts written with explicit null reference defaults.
        old, idem = replay(session, request, user, payload)
    if old is not None:
        return old
    students = set(body.student_ids)
    for ident in students:
        student = session.get(User, ident)
        if (
            not student
            or student.role != "student"
            or not relation(session, user.id, ident)
        ):
            error(403, "包含未授权学生")
        reviewer = session.get(User, body.reviewer_id)
        if (
            not reviewer
            or reviewer.role != "teacher"
            or not relation(session, body.reviewer_id, ident)
        ):
            error(422, "复核人必须对全部学生具有有效审核范围")
    if body.deadline.tzinfo is None:
        error(422, "截止时间必须包含时区")
    builtins = {rule["id"]: rule["requirements"] for rule in BUILTIN_RULES}
    requirements = DEFAULT_RULE["requirements"]
    if body.rule_id == "midterm-1":
        requirements = annual_requirements(body.assessment_profile, body.required_credits)
    elif body.rule_id in builtins:
        requirements = builtins[body.rule_id]
    elif body.rule_id != "annual-1":
        rule = session.get(RuleTemplate, body.rule_id)
        if not rule or rule.created_by != user.id:
            error(404, "规则版本不存在或无权使用")
        requirements = rule.requirements
    if not isinstance(requirements, dict):
        error(500, "任务规则配置无效")
    try:
        requirements = apply_reference_requirements(
            cast(dict[str, object], requirements),
            body.reference_kinds,
            body.reference_start,
            body.reference_end,
        )
    except ValueError as exc:
        error(422, str(exc))
    review_deadline = None
    if body.review_deadline is not None:
        if requirements.get("kind") not in ASSESSMENT_KINDS:
            error(422, "仅奖学金或中期考核任务可设置核对截止时间")
        review_deadline = validated_review_deadline(body.review_deadline, body.deadline)
    task = Task(
        id=uid(),
        title=body.title,
        period=body.period,
        deadline=body.deadline.astimezone(UTC).isoformat(),
        review_deadline=review_deadline,
        reviewer_id=body.reviewer_id,
        requirements=requirements,
        created_by=user.id,
    )
    session.add(task)
    session.flush()
    for student in students:
        session.add(Assignment(task_id=task.id, student_id=student))
    audit(session, user, "task.published", task.id)
    return finish(session, idem, {"id": task.id})


@router.get("/api/v1/me/tasks")
def tasks(user=Depends(authenticated), session=Depends(get_session)):
    if user.role == "student":
        rows = session.scalars(
            select(Task).join(Assignment).where(Assignment.student_id == user.id)
        ).all()
    elif user.role == "manager":
        rows = session.scalars(select(Task).where(Task.created_by == user.id)).all()
    else:
        rows = session.scalars(select(Task).where(Task.reviewer_id == user.id)).all()

    allowed = set(scope_ids(session, user))
    result = []
    for t in rows:
        assigned = list(
            session.scalars(
                select(Assignment.student_id).where(Assignment.task_id == t.id)
            )
        )
        visible = [sid for sid in assigned if sid in allowed]
        if visible:
            result.append(
                dict(
                    id=t.id,
                    title=t.title,
                    period=t.period,
                    deadline=t.deadline,
                    review_deadline=t.review_deadline,
                    publication_status=t.assessment_status,
                    requirements=t.requirements,
                    reviewer_id=t.reviewer_id,
                    student_ids=visible,
                )
            )
    return result
