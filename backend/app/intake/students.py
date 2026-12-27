"""Independent student identity and compatibility with the account-based workspace."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy import (
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    and_,
    func,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.sql.elements import ColumnElement

from ..db import Base, StudentProfile, Supervision, User
from ..mcp.contracts import MANAGER, STAFF, STUDENT, Arguments, Context, Tool, tool
from .contracts import Material, Outcome
from .roster_store import student_evidence

Number = Annotated[
    str,
    Field(
        min_length=1,
        max_length=100,
        pattern=r"^(?:[A-Za-z0-9-]|_[A-Za-z0-9-])[A-Za-z0-9_-]*$",
    ),
]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Degree = Literal["博士", "硕士", "未标注"]
ProfileField = Literal["year", "degree", "major", "direction", "stage"]
PROFILE_FIELDS: tuple[ProfileField, ...] = (
    "year",
    "degree",
    "major",
    "direction",
    "stage",
)


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


class StudentRecord(Base):
    __tablename__ = "student_records"
    __table_args__ = (Index("ix_student_records_name", "name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    student_number: Mapped[str] = mapped_column(String(100), unique=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    year: Mapped[str | None] = mapped_column(String(30))
    degree: Mapped[str | None] = mapped_column(String(20))
    major: Mapped[str | None] = mapped_column(String(100))
    direction: Mapped[str | None] = mapped_column(String(200))
    stage: Mapped[str | None] = mapped_column(String(60))
    manually_cleared: Mapped[str] = mapped_column(String(80), default="")
    version: Mapped[int] = mapped_column(default=1)
    __mapper_args__: Mapping[str, object] = {"version_id_col": version}


class StudentRecordSupervision(Base):
    __tablename__ = "student_record_supervisions"
    __table_args__ = (
        UniqueConstraint("student_id", "teacher_id"),
        Index("ix_student_record_supervisions_teacher", "teacher_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("student_records.id"))
    teacher_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    valid_from: Mapped[str] = mapped_column(String(40))
    valid_to: Mapped[str | None] = mapped_column(String(40))


class ProfileValues(Arguments):
    year: Annotated[str, Field(min_length=1, max_length=30)] | None = None
    degree: Degree | None = None
    major: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    direction: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    stage: Annotated[str, Field(min_length=1, max_length=60)] | None = None

    def values(self) -> dict[ProfileField, str | None]:
        return {
            "year": self.year,
            "degree": self.degree,
            "major": self.major,
            "direction": self.direction,
            "stage": self.stage,
        }


class StudentLocator(Arguments):
    student_id: Annotated[str, Field(min_length=1, max_length=36)] | None = None
    student_number: Number | None = None

    @model_validator(mode="after")
    def exactly_one_identifier(self):
        if (self.student_id is None) == (self.student_number is None):
            raise ValueError("请提供 student_id 或 student_number，两者择一")
        return self


class CreateStudent(ProfileValues):
    student_number: Number
    name: Name


class UpdateStudent(StudentLocator, ProfileValues):
    expected_version: Annotated[int, Field(ge=0)] | None = None
    name: Name | None = None


class BindAccount(StudentLocator):
    expected_version: Annotated[int, Field(ge=0)]
    user_id: Annotated[str, Field(min_length=1, max_length=36)]


class ChangeSupervision(StudentLocator):
    expected_version: Annotated[int, Field(ge=0)]
    teacher_id: Annotated[str, Field(min_length=1, max_length=36)]
    action: Literal["add", "remove"]


class ListStudentRecords(Arguments):
    name: Name | None = None
    student_number: Number | None = None
    bound: bool | None = None
    after: Annotated[str, Field(min_length=1, max_length=36)] | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 30


@dataclass(frozen=True)
class Student:
    record: StudentRecord | None
    account: User | None
    profile: StudentProfile | None

    @property
    def id(self) -> str:
        if self.record is not None:
            return self.record.id
        assert self.account is not None
        return self.account.id

    @property
    def name(self) -> str:
        if self.account is not None:
            return self.account.name
        assert self.record is not None
        return self.record.name

    @property
    def number(self) -> str:
        if self.record is not None:
            return self.record.student_number
        if self.profile is not None:
            return self.profile.number
        assert self.account is not None
        return self.account.username

    @property
    def version(self) -> int:
        return self.record.version if self.record is not None else 0

    def value(self, field: ProfileField) -> str | None:
        row = self.profile or self.record
        if row is None:
            return None
        value = {
            "year": row.year,
            "degree": row.degree,
            "major": row.major,
            "direction": row.direction,
            "stage": row.stage,
        }[field]
        if value == "" or (
            field == "degree" and value == "未标注" and self.cleared(field)
        ):
            return None
        return value

    def cleared(self, field: ProfileField) -> bool:
        return self.record is not None and field in self.record.manually_cleared.split(
            ","
        )

    def view(self) -> dict[str, object]:
        return {
            "student_id": self.id,
            "student_number": self.number,
            "user_id": self.account.id if self.account else None,
            "name": self.name,
            "version": self.version,
            **{field: self.value(field) for field in PROFILE_FIELDS},
        }


def current_role(ctx: Context) -> str:
    result = ctx.session.execute(
        select(User.role, User.enabled).where(User.id == ctx.user.id)
    ).one_or_none()
    if result is None or result[1] != 1 or result[0] != ctx.user.role:
        raise HTTPException(403, "当前操作权限已失效")
    return result[0]


def _legacy_scope(teacher_id: str) -> ColumnElement[bool]:
    instant = timestamp()
    return (
        select(Supervision.id)
        .where(
            Supervision.student_id == User.id,
            Supervision.teacher_id == teacher_id,
            Supervision.valid_from <= instant,
            or_(Supervision.valid_to.is_(None), Supervision.valid_to > instant),
        )
        .correlate(User)
        .exists()
    )


def _record_scope(teacher_id: str) -> ColumnElement[bool]:
    instant = timestamp()
    return (
        select(StudentRecordSupervision.id)
        .where(
            StudentRecordSupervision.student_id == StudentRecord.id,
            StudentRecordSupervision.teacher_id == teacher_id,
            StudentRecordSupervision.valid_from <= instant,
            or_(
                StudentRecordSupervision.valid_to.is_(None),
                StudentRecordSupervision.valid_to > instant,
            ),
        )
        .correlate(StudentRecord)
        .exists()
    )


def _visible_record(ctx: Context) -> ColumnElement[bool]:
    if ctx.user.role == "student":
        return and_(User.id == ctx.user.id, User.role == "student")
    return or_(
        and_(StudentRecord.user_id.is_(None), _record_scope(ctx.user.id)),
        and_(User.role == "student", _legacy_scope(ctx.user.id)),
    )


def _visible_legacy(ctx: Context) -> ColumnElement[bool]:
    if ctx.user.role == "student":
        return User.id == ctx.user.id
    return _legacy_scope(ctx.user.id)


def _records():
    return (
        select(StudentRecord, User, StudentProfile)
        .outerjoin(User, User.id == StudentRecord.user_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .execution_options(populate_existing=True)
    )


def _legacy():
    return (
        select(User, StudentProfile)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .where(
            User.role == "student",
            ~select(StudentRecord.id)
            .where(StudentRecord.user_id == User.id)
            .correlate(User)
            .exists(),
        )
        .execution_options(populate_existing=True)
    )


def find_student(
    ctx: Context, locator: StudentLocator, *, lock: bool = False
) -> Student | None:
    if current_role(ctx) not in STAFF | STUDENT:
        raise HTTPException(403, "无权访问学生档案")
    records = _records().where(_visible_record(ctx))
    legacy = _legacy().where(_visible_legacy(ctx))
    if locator.student_number is not None:
        records = records.where(StudentRecord.student_number == locator.student_number)
        legacy = legacy.where(
            func.coalesce(StudentProfile.number, User.username)
            == locator.student_number
        )
        # An existing record reserves the number even if it is outside this caller's scope.
        legacy = legacy.where(
            ~select(StudentRecord.id)
            .where(StudentRecord.student_number == locator.student_number)
            .exists()
        )
    else:
        records = records.where(
            or_(StudentRecord.id == locator.student_id, User.id == locator.student_id)
        )
        legacy = legacy.where(User.id == locator.student_id)
    if lock:
        records = records.with_for_update(of=StudentRecord)
        legacy = legacy.with_for_update(of=User)
    row = ctx.session.execute(records).one_or_none()
    if row:
        student = Student(*row)
    else:
        old = ctx.session.execute(legacy.order_by(User.id).limit(2)).all()
        if len(old) != 1:
            return None
        student = Student(None, *old[0])
    if lock and student.profile is not None:
        ctx.session.refresh(student.profile, with_for_update=True)
        if student.number != student.profile.number:
            raise HTTPException(409, "账号学号与主档不一致，请核对")
    return student


def get_student(ctx: Context, args: StudentLocator) -> dict[str, object]:
    student = _required_student(ctx, args)
    return {**student.view(), "evidence": student_evidence(ctx.session, student.id)}


def matching_students(
    ctx: Context, numbers: set[str], names: set[str]
) -> list[Student]:
    if current_role(ctx) not in STAFF:
        raise HTTPException(403, "仅教师可匹配批量材料")
    records = _records().where(
        _visible_record(ctx),
        or_(
            StudentRecord.student_number.in_(numbers),
            func.coalesce(User.name, StudentRecord.name).in_(names),
        ),
    )
    legacy = _legacy().where(
        _visible_legacy(ctx),
        or_(
            func.coalesce(StudentProfile.number, User.username).in_(numbers),
            User.name.in_(names),
        ),
    )
    matches = [Student(*row) for row in ctx.session.execute(records)]
    matches.extend(Student(None, *row) for row in ctx.session.execute(legacy))
    return matches


def visible_students(ctx: Context, args: ListStudentRecords) -> list[Student]:
    if current_role(ctx) not in STAFF | STUDENT:
        raise HTTPException(403, "无权访问学生档案")
    records = _records().where(_visible_record(ctx))
    legacy = _legacy().where(_visible_legacy(ctx))
    if args.name is not None:
        records = records.where(
            func.coalesce(User.name, StudentRecord.name) == args.name
        )
        legacy = legacy.where(User.name == args.name)
    if args.student_number is not None:
        records = records.where(StudentRecord.student_number == args.student_number)
        legacy = legacy.where(
            func.coalesce(StudentProfile.number, User.username) == args.student_number
        )
    if args.after is not None:
        records = records.where(StudentRecord.id > args.after)
        legacy = legacy.where(User.id > args.after)
    if args.bound is not None:
        records = records.where(
            StudentRecord.user_id.is_not(None)
            if args.bound
            else StudentRecord.user_id.is_(None)
        )
    limit = args.limit + 1
    students = [
        Student(*row)
        for row in ctx.session.execute(records.order_by(StudentRecord.id).limit(limit))
    ]
    if args.bound is not False:
        students.extend(
            Student(None, *row)
            for row in ctx.session.execute(legacy.order_by(User.id).limit(limit))
        )
    students.sort(key=lambda student: student.id)
    return students


def list_student_records(ctx: Context, args: ListStudentRecords) -> dict[str, object]:
    students = visible_students(ctx, args)
    return {
        "items": [student.view() for student in students[: args.limit]],
        "next_after": students[args.limit - 1].id
        if len(students) > args.limit
        else None,
    }


def _required_student(
    ctx: Context, args: StudentLocator, *, lock: bool = False
) -> Student:
    student = find_student(ctx, args, lock=lock)
    if student is None:
        raise HTTPException(404, "学生档案不存在或无权访问")
    return student


def _manager(ctx: Context) -> None:
    if current_role(ctx) != "manager":
        raise HTTPException(403, "仅当前有权限的管理教师可办理")


def number_reserved(session: Session, number: str) -> bool:
    legacy_without_profile = (
        select(User.id)
        .join(Supervision, Supervision.student_id == User.id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .where(
            User.role == "student",
            User.username == number,
            StudentProfile.user_id.is_(None),
        )
    )
    return bool(
        session.scalar(
            select(
                or_(
                    select(StudentRecord.id)
                    .where(StudentRecord.student_number == number)
                    .exists(),
                    select(StudentProfile.user_id)
                    .where(StudentProfile.number == number)
                    .exists(),
                    legacy_without_profile.exists(),
                )
            )
        )
    )


def _insert_record(session: Session, values: dict[str, object]) -> StudentRecord | None:
    insert = (
        pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    )
    return session.scalar(
        insert(StudentRecord)
        .values(**values)
        .on_conflict_do_nothing()
        .returning(StudentRecord)
    )


def create_record(ctx: Context, args: CreateStudent) -> Student:
    _manager(ctx)
    # Duplicate handling in intake separately compares evidence on the visible record.
    if number_reserved(ctx.session, args.student_number):
        raise HTTPException(409, "学号已占用，请核对档案或管理范围")
    row = _insert_record(
        ctx.session,
        {
            "id": str(uuid4()),
            "student_number": args.student_number,
            "name": args.name,
            **args.values(),
        },
    )
    if row is None:
        raise HTTPException(409, "学号已占用，请核对档案或管理范围")
    ctx.session.add(
        StudentRecordSupervision(
            id=str(uuid4()),
            student_id=row.id,
            teacher_id=ctx.user.id,
            valid_from=timestamp(),
        )
    )
    ctx.session.flush()
    return Student(row, None, None)


def create_student_record(ctx: Context, args: CreateStudent) -> dict[str, object]:
    _manager(ctx)
    student = find_student(ctx, StudentLocator(student_number=args.student_number))
    if (
        student
        and student.name == args.name
        and all(
            value is None or value == student.value(field)
            for field, value in args.values().items()
        )
    ):
        return {**student.view(), "action": "existing"}
    return create_record(ctx, args).view()


def _materialize(session: Session, student: Student) -> Student:
    if student.record is not None:
        return student
    account = student.account
    assert account is not None
    row = _insert_record(
        session,
        {
            "id": account.id,
            "student_number": student.number,
            "name": account.name,
            "user_id": account.id,
            **{field: student.value(field) for field in PROFILE_FIELDS},
        },
    )
    if row is None:
        row = session.scalar(
            select(StudentRecord)
            .where(StudentRecord.user_id == account.id)
            .with_for_update()
        )
    if row is None or row.student_number != student.number:
        raise HTTPException(409, "旧账号与现有学生档案的学号冲突")
    return Student(row, account, student.profile)


def materialize_student(ctx: Context, student: Student) -> Student:
    """Give an account already in the caller's current scope a durable record ID."""
    if current_role(ctx) not in STAFF:
        raise HTTPException(403, "无权登记学生档案")
    return _materialize(ctx.session, student)


def backfill_student_records(
    session: Session, *, after: str = "", limit: int = 500
) -> dict[str, object]:
    """One migration batch. Preserve legacy IDs and report gaps without guessing account identity."""
    candidates = session.execute(
        select(User, StudentProfile)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
        .where(User.role == "student", User.id > after)
        .order_by(User.id)
        .limit(limit)
    ).all()
    mapped = 0
    anomalies: list[dict[str, str]] = []
    for account, legacy_profile in candidates:
        profile: StudentProfile | None = legacy_profile
        # A username alone is insufficient evidence for a permanent migration mapping.
        if not profile:
            anomalies.append(
                {"user_id": account.id, "reason": "missing_student_profile"}
            )
            continue
        try:
            _materialize(session, Student(None, account, profile))
        except HTTPException:
            anomalies.append(
                {"user_id": account.id, "reason": "student_number_conflict"}
            )
        else:
            mapped += 1
    return {
        "mapped": mapped,
        "anomalies": anomalies,
        "next_after": candidates[-1][0].id
        if candidates and len(candidates) == limit
        else None,
    }


def sync_legacy_student(session: Session, user_id: str) -> StudentRecord:
    """Project an authorized legacy create/edit into the same transaction and version."""
    session.flush()
    account = session.get(User, user_id)
    profile = session.get(StudentProfile, user_id)
    if account is None or account.role != "student" or profile is None:
        raise HTTPException(409, "旧账号尚缺有效学生资料")
    legacy = Student(None, account, profile)
    student = _materialize(session, legacy)
    record = student.record
    assert record is not None
    record.name = account.name
    _write_profile(
        student,
        {
            field: legacy.value(field)
            for field in PROFILE_FIELDS
            if legacy.value(field) is not None
            and not (
                field == "degree"
                and legacy.value(field) == "未标注"
                and student.cleared(field)
            )
        },
    )
    session.flush()
    return record


def _expected(student: Student, version: int | None) -> None:
    if version is not None and student.version != version:
        raise HTTPException(409, "学生档案版本已变化，请重新查询")


def _new_profile(session: Session, user_id: str, student: Student) -> StudentProfile:
    if session.scalar(
        select(StudentProfile.user_id).where(StudentProfile.number == student.number)
    ):
        raise HTTPException(409, "学号已归属其他学生账号，请核对")
    profile = StudentProfile(user_id=user_id, number=student.number)
    for field in PROFILE_FIELDS:
        setattr(
            profile,
            field,
            student.value(field) or ("未标注" if field == "degree" else ""),
        )
    session.add(profile)
    return profile


def _write_profile(student: Student, fields: dict[ProfileField, str | None]) -> None:
    record = student.record
    assert record is not None
    cleared = set(record.manually_cleared.split(",")) - {""}
    for field, value in fields.items():
        if value is None:
            cleared.add(field)
        else:
            cleared.discard(field)
        setattr(record, field, value)
        if student.profile is not None:
            # Older clients expect non-null strings.
            setattr(
                student.profile,
                field,
                value if value is not None else ("未标注" if field == "degree" else ""),
            )
    record.manually_cleared = ",".join(sorted(cleared))


def update_student_profile(ctx: Context, args: UpdateStudent) -> dict[str, object]:
    _manager(ctx)
    fields: dict[ProfileField, str | None] = {
        field: value
        for field, value in args.values().items()
        if field in args.model_fields_set
    }
    if not fields and args.name is None:
        raise HTTPException(422, "请提供要更新的档案字段")
    student = _required_student(ctx, args, lock=True)
    _expected(student, args.expected_version)
    student = _materialize(ctx.session, student)
    if student.account is not None and student.profile is None:
        profile = _new_profile(ctx.session, student.account.id, student)
        student = Student(student.record, student.account, profile)
    assert student.record is not None
    _write_profile(student, fields)
    if args.name is not None:
        student.record.name = args.name
        if student.account is not None:
            student.account.name = args.name
    # Includes changes projected through an existing legacy profile.
    student.record.version += 1
    ctx.session.flush()
    return student.view()


def fill_profile(
    ctx: Context, student: Student, fields: dict[ProfileField, str | None]
) -> Student:
    _manager(ctx)
    student = _materialize(ctx.session, student)
    if fields:
        _write_profile(student, fields)
        ctx.session.flush()
    return student


def _sync_supervision(
    session: Session,
    user_id: str,
    teacher_id: str,
    active: bool,
    *,
    binding: StudentRecordSupervision | None = None,
) -> None:
    current = session.scalar(
        select(Supervision)
        .where(
            Supervision.student_id == user_id,
            Supervision.teacher_id == teacher_id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    now = timestamp()
    if current is None:
        if active:
            session.add(
                Supervision(
                    student_id=user_id,
                    teacher_id=teacher_id,
                    valid_from=now,
                    valid_to=binding.valid_to if binding else None,
                )
            )
    elif binding is not None:
        # Binding cannot reinstate a revoked legacy relationship or extend a time limit.
        return
    elif active and not (
        current.valid_from <= now
        and (current.valid_to is None or current.valid_to > now)
    ):
        current.valid_from = now
        current.valid_to = None
    elif not active and (current.valid_to is None or current.valid_to > now):
        current.valid_to = now


def request_account_binding(ctx: Context, args: BindAccount) -> dict[str, object]:
    _manager(ctx)
    student = _required_student(ctx, args, lock=True)
    _expected(student, args.expected_version)
    if student.account is not None:
        if student.account.id == args.user_id:
            return student.view()
        raise HTTPException(409, "学生档案已绑定账号")
    account = ctx.session.scalar(
        select(User)
        .where(
            User.id == args.user_id,
            User.role == "student",
            User.enabled == 1,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if account is None:
        raise HTTPException(404, "未找到可绑定的有效学生账号")
    # Do not absorb an account with an existing institutional relationship outside the manager's scope.
    supervised = ctx.session.scalar(
        select(Supervision.id).where(Supervision.student_id == account.id).limit(1)
    )
    if supervised is not None and not ctx.session.scalar(
        select(User.id).where(User.id == account.id, _legacy_scope(ctx.user.id))
    ):
        raise HTTPException(404, "未找到可绑定的有效学生账号")
    profile = ctx.session.get(
        StudentProfile, account.id, populate_existing=True, with_for_update=True
    )
    if (
        account.name != student.name
        or (profile.number if profile else account.username) != student.number
    ):
        raise HTTPException(409, "学生账号的姓名与学号须与档案一致")
    if ctx.session.scalar(
        select(StudentRecord.id).where(StudentRecord.user_id == account.id)
    ):
        raise HTTPException(409, "学生账号已绑定其他档案")
    legacy = Student(None, account, profile)
    if profile is not None and any(
        (student.value(field) is not None or student.cleared(field))
        and legacy.value(field) not in (None, "待补录", "未标注", student.value(field))
        for field in PROFILE_FIELDS
    ):
        raise HTTPException(409, "账号已有学生资料与档案冲突，请先核对")
    record = student.record
    assert record is not None
    if profile is None:
        profile = _new_profile(ctx.session, account.id, student)
    else:
        for field in PROFILE_FIELDS:
            value = student.value(field)
            if value is not None:
                setattr(profile, field, value)
            elif not student.cleared(field):
                setattr(record, field, legacy.value(field))
    record.user_id = account.id
    now = timestamp()
    links = ctx.session.scalars(
        select(StudentRecordSupervision)
        .where(
            StudentRecordSupervision.student_id == record.id,
            StudentRecordSupervision.valid_from <= now,
            or_(
                StudentRecordSupervision.valid_to.is_(None),
                StudentRecordSupervision.valid_to > now,
            ),
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    for link in links:
        _sync_supervision(ctx.session, account.id, link.teacher_id, True, binding=link)
    ctx.session.flush()
    return Student(record, account, profile).view()


def _eligible_teacher(ctx: Context, teacher_id: str) -> bool:
    teacher = ctx.session.scalar(
        select(User.id).where(
            User.id == teacher_id,
            User.role == "teacher",
            User.enabled == 1,
        )
    )
    if teacher is None:
        return False
    now = timestamp()
    return bool(
        ctx.session.scalar(
            select(User.id)
            .join(Supervision, Supervision.student_id == User.id)
            .where(
                User.role == "student",
                _legacy_scope(ctx.user.id),
                Supervision.teacher_id == teacher_id,
                Supervision.valid_from <= now,
                or_(Supervision.valid_to.is_(None), Supervision.valid_to > now),
            )
            .limit(1)
        )
        or ctx.session.scalar(
            select(StudentRecord.id)
            .join(
                StudentRecordSupervision,
                StudentRecordSupervision.student_id == StudentRecord.id,
            )
            .where(
                StudentRecord.user_id.is_(None),
                _record_scope(ctx.user.id),
                StudentRecordSupervision.teacher_id == teacher_id,
                StudentRecordSupervision.valid_from <= now,
                or_(
                    StudentRecordSupervision.valid_to.is_(None),
                    StudentRecordSupervision.valid_to > now,
                ),
            )
            .limit(1)
        )
    )


def change_supervision(ctx: Context, args: ChangeSupervision) -> dict[str, object]:
    _manager(ctx)
    student = _required_student(ctx, args, lock=True)
    _expected(student, args.expected_version)
    if args.teacher_id == ctx.user.id:
        raise HTTPException(422, "请选择要调整的指导教师")
    active = args.action == "add"
    if active and not _eligible_teacher(ctx, args.teacher_id):
        raise HTTPException(404, "指导教师不在你的当前管理范围内")
    if not active and not ctx.session.scalar(
        select(User.id).where(
            User.id == args.teacher_id,
            User.role == "teacher",
        )
    ):
        raise HTTPException(404, "请选择指导教师")
    student = _materialize(ctx.session, student)
    record = student.record
    assert record is not None
    if student.account is not None:
        _sync_supervision(ctx.session, student.account.id, args.teacher_id, active)
    else:
        link = ctx.session.scalar(
            select(StudentRecordSupervision).where(
                StudentRecordSupervision.student_id == record.id,
                StudentRecordSupervision.teacher_id == args.teacher_id,
            )
        )
        now = timestamp()
        if link is None and active:
            ctx.session.add(
                StudentRecordSupervision(
                    id=str(uuid4()),
                    student_id=record.id,
                    teacher_id=args.teacher_id,
                    valid_from=now,
                )
            )
        elif link is not None:
            if active and not (
                link.valid_from <= now
                and (link.valid_to is None or link.valid_to > now)
            ):
                link.valid_from = now
                link.valid_to = None
            if not active and (link.valid_to is None or link.valid_to > now):
                link.valid_to = now
    record.version += 1
    ctx.session.flush()
    return student.view()


def process(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
    from .roster import process_materials

    return process_materials(ctx, materials, preview)


def resolve(ctx: Context, old: Outcome, answer: dict[str, object]) -> Outcome:
    from .roster import resolve_material

    return resolve_material(ctx, old, answer)


TOOLS: tuple[Tool, ...] = (
    tool(
        "get_student",
        "按学号或档案 ID 查看当前授权的学生主档",
        STAFF | STUDENT,
        StudentLocator,
        get_student,
    ),
    tool(
        "list_student_records",
        "分页查看当前授权的学生档案，包含尚未绑定账号的档案",
        STAFF | STUDENT,
        ListStudentRecords,
        list_student_records,
    ),
    tool(
        "create_student_record",
        "创建独立学生主档，学号保留前导零，账号须另行绑定",
        MANAGER,
        CreateStudent,
        create_student_record,
        write=True,
    ),
    tool(
        "update_student_profile",
        "指定要修改的主档字段，传 null 可以清空可选字段",
        MANAGER,
        UpdateStudent,
        update_student_profile,
        write=True,
    ),
    tool(
        "request_account_binding",
        "申请把独立学生主档绑定到同名同学号的有效校内学生账号，需本人确认",
        MANAGER,
        BindAccount,
        request_account_binding,
        confirm=True,
    ),
    tool(
        "change_supervision",
        "申请增加或移除学生的指导教师，需本人确认",
        MANAGER,
        ChangeSupervision,
        change_supervision,
        confirm=True,
    ),
)
