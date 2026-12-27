"""Student consent for delegated work on a single submission draft."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC
from typing import Literal, Self, cast

from fastapi import HTTPException
from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    JsonValue,
    TypeAdapter,
    model_validator,
)
from sqlalchemy import (
    JSON,
    ColumnElement,
    ForeignKey,
    Index,
    Select,
    String,
    UniqueConstraint,
    event,
    select,
)
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column

from .. import access
from ..db import Audit, Base, File, Submission, Supervision, User, now, uid
from ..submissions import annual
from ..submissions.commands import CommandError
from . import domain_submissions
from .contracts import STAFF, STUDENT, Context, Tool, tool
from .domain_common import PARTICIPANTS, Identifier, Page, SubmissionId, body_without

Capability = Literal["view", "fill", "submit"]
_active_supervision = cast(
    Callable[[str], ColumnElement[bool]], access.active_supervision
)
_can_edit = cast(Callable[[Session, Submission], bool], annual.can_edit)
_result = TypeAdapter(dict[str, object])


class SubmissionGrant(Base):
    __tablename__ = "mcp_submission_grants"
    __table_args__ = (
        UniqueConstraint("student_id", "submission_id", "delegate_id"),
        Index("ix_mcp_submission_grants_delegate", "delegate_id", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    delegate_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    delegate_role: Mapped[str] = mapped_column(String(30))
    # Historical bindings survive removal of a supervision. A new term needs consent.
    supervision_id: Mapped[str] = mapped_column(String(36))
    supervision_from: Mapped[str] = mapped_column(String(40))
    # Freezing a draft changes current_version_id, ending access to subsequent drafts.
    draft_version_id: Mapped[str | None] = mapped_column(String(36))
    capabilities: Mapped[list[str]] = mapped_column(JSON)
    version: Mapped[int]
    updated_at: Mapped[str] = mapped_column(String(40))
    expires_at: Mapped[str] = mapped_column(String(40))
    revoked_at: Mapped[str | None] = mapped_column(String(40))


class GrantEvent(Base):
    """Link an actor's audit row to the precise consent and draft revision used."""

    __tablename__ = "mcp_grant_events"

    audit_id: Mapped[str] = mapped_column(ForeignKey("audit_logs.id"), primary_key=True)
    grant_id: Mapped[str] = mapped_column(
        ForeignKey("mcp_submission_grants.id"), index=True
    )
    grant_version: Mapped[int]
    lock_version: Mapped[int]
    capabilities: Mapped[list[str]] = mapped_column(JSON)
    expires_at: Mapped[str] = mapped_column(String(40))


class GrantList(Page):
    submission_id: Identifier | None = None


class GrantChange(SubmissionId):
    delegate_id: Identifier
    action: Literal["grant", "revoke"]
    expected_grant_version: int = Field(
        ge=0,
        strict=True,
        description="首次授权传 0，其余传 list_grants 返回的 grant_version。",
    )
    expected_version: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="授予或替换权限时必填，取工作稿 lock_version。",
    )
    capabilities: list[Capability] = Field(default_factory=list, max_length=3)
    expires_at: AwareDatetime | None = Field(
        default=None, description="带时区的授权截止时间。"
    )

    @model_validator(mode="after")
    def check_change(self) -> Self:
        if self.action == "grant":
            if (
                not self.capabilities
                or self.expires_at is None
                or self.expected_version is None
            ):
                raise ValueError("授权需要提供权限、截止时间和工作稿版本")
            if len(self.capabilities) != len(set(self.capabilities)):
                raise ValueError("代办权限不能重复")
        elif (
            self.capabilities
            or self.expires_at is not None
            or not self.expected_grant_version
        ):
            raise ValueError("撤回时请指定已有授权版本，省略权限和截止时间")
        return self


class Delegated(SubmissionId):
    grant_id: Identifier
    expected_grant_version: int = Field(ge=1, strict=True)


class DelegatedSave(Delegated, domain_submissions.SaveDraft):
    pass


class DelegatedSubmit(Delegated, domain_submissions.SubmitForReview):
    pass


def _live_grants() -> Select[SubmissionGrant, User, Submission]:
    delegate = aliased(User)
    instant = now()
    return (
        select(SubmissionGrant, User, Submission)
        .select_from(SubmissionGrant)
        .join(User, User.id == SubmissionGrant.student_id)
        .join(delegate, delegate.id == SubmissionGrant.delegate_id)
        .join(Submission, Submission.id == SubmissionGrant.submission_id)
        .join(Supervision, Supervision.id == SubmissionGrant.supervision_id)
        .where(
            SubmissionGrant.revoked_at.is_(None),
            SubmissionGrant.expires_at > instant,
            SubmissionGrant.student_id != SubmissionGrant.delegate_id,
            User.enabled == 1,
            User.role == "student",
            delegate.enabled == 1,
            delegate.role.in_(STAFF),
            delegate.role == SubmissionGrant.delegate_role,
            Submission.student_id == User.id,
            Supervision.student_id == User.id,
            Supervision.teacher_id == delegate.id,
            Supervision.valid_from == SubmissionGrant.supervision_from,
            _active_supervision(instant),
        )
    )


def scope_version(ctx: Context) -> str:
    """Fingerprint incoming consent, independent of draft changes caused by the operation."""
    rows = ctx.session.execute(
        _live_grants()
        .where(SubmissionGrant.delegate_id == ctx.user.id)
        .with_only_columns(
            SubmissionGrant.id,
            SubmissionGrant.version,
            SubmissionGrant.expires_at,
            SubmissionGrant.capabilities,
            Supervision.valid_to,
        )
        .order_by(SubmissionGrant.id)
    )
    data = json.dumps([tuple(row) for row in rows], separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _actor(ctx: Context, allowed: frozenset[str]) -> User:
    actor = ctx.session.get(User, ctx.user.id, populate_existing=True)
    if not actor or not actor.enabled or actor.role not in allowed:
        raise HTTPException(403, "当前账号无权执行该代办操作")
    return actor


def _begin_audited_operation(session: Session) -> None:
    # Legacy sqlite3 does not start a transaction for SELECT or SAVEPOINT.
    connection = session.connection()
    driver = connection.connection.driver_connection
    if isinstance(driver, sqlite3.Connection) and not driver.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _describe(
    grant: SubmissionGrant, sub: Submission, active: bool
) -> dict[str, object]:
    return {
        "grant_id": grant.id,
        "grant_version": grant.version,
        "student_id": grant.student_id,
        "delegate_id": grant.delegate_id,
        "submission_id": grant.submission_id,
        "lock_version": sub.lock_version,
        "capabilities": grant.capabilities,
        "expires_at": grant.expires_at,
        "updated_at": grant.updated_at,
        "revoked_at": grant.revoked_at,
        "active": active,
    }


def list_grants(ctx: Context, args: GrantList) -> dict[str, object]:
    actor = _actor(ctx, PARTICIPANTS)
    live = (
        _live_grants()
        .where(
            Submission.current_version_id.is_not_distinct_from(
                SubmissionGrant.draft_version_id
            )
        )
        .with_only_columns(SubmissionGrant.id)
    )
    active = live.subquery()
    query = (
        select(SubmissionGrant, Submission, active.c.id.is_not(None))
        .join(Submission, Submission.id == SubmissionGrant.submission_id)
        .outerjoin(active, active.c.id == SubmissionGrant.id)
        .where(Submission.student_id == SubmissionGrant.student_id)
        .execution_options(populate_existing=True)
    )
    owner = actor.role == "student"
    if owner:
        query = query.where(SubmissionGrant.student_id == actor.id)
    else:
        query = query.where(
            SubmissionGrant.delegate_id == actor.id, active.c.id.is_not(None)
        )
    if args.submission_id:
        query = query.where(Submission.id == args.submission_id)
    rows = ctx.session.execute(
        query.order_by(SubmissionGrant.id).offset(args.offset).limit(args.limit + 1)
    ).all()
    items: list[dict[str, object]] = []
    for grant, sub, valid in rows[: args.limit]:
        usable = valid and _can_edit(ctx.session, sub)
        if owner or usable:
            items.append(_describe(grant, sub, usable))
    return {
        "items": items,
        "next_offset": args.offset + args.limit if len(rows) > args.limit else None,
    }


def _record(
    session: Session, grant: SubmissionGrant, audit: Audit, lock_version: int
) -> None:
    # Time can pass while a domain command waits for locks or checks attachments.
    if (
        audit.actor_id != grant.student_id
        and session.scalar(
            _live_grants()
            .with_only_columns(SubmissionGrant.id)
            .where(
                SubmissionGrant.id == grant.id,
                SubmissionGrant.delegate_id == audit.actor_id,
                SubmissionGrant.version == grant.version,
            )
        )
        is None
    ):
        raise HTTPException(403, "代办授权已失效")
    session.flush()
    session.add(
        GrantEvent(
            audit_id=audit.id,
            grant_id=grant.id,
            grant_version=grant.version,
            lock_version=lock_version,
            capabilities=grant.capabilities,
            expires_at=grant.expires_at,
        )
    )
    session.flush()


def _set_consent(
    ctx: Context, sub: Submission, grant: SubmissionGrant, args: GrantChange
) -> None:
    if not _can_edit(ctx.session, sub):
        raise HTTPException(409, "仅可授权办理当前可编辑的工作稿")
    row = ctx.session.execute(
        select(User, Supervision)
        .join(Supervision, Supervision.teacher_id == User.id)
        .where(
            User.id == args.delegate_id,
            User.enabled == 1,
            User.role.in_(STAFF),
            Supervision.student_id == sub.student_id,
            _active_supervision(now()),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise HTTPException(403, "仅能授权给当前指导范围内的教师或管理人员")
    delegate, relation = row
    instant = now()
    if relation.valid_to is not None and relation.valid_to <= instant:
        raise HTTPException(403, "指导关系已到期")
    if (
        args.expires_at is None
        or args.expires_at.astimezone(UTC).isoformat() <= instant
    ):
        raise HTTPException(422, "请提供将来的授权截止时间")
    grant.delegate_role = delegate.role
    grant.supervision_id = relation.id
    grant.supervision_from = relation.valid_from
    grant.draft_version_id = sub.current_version_id
    grant.capabilities = sorted(args.capabilities)
    grant.expires_at = args.expires_at.astimezone(UTC).isoformat()
    grant.revoked_at = None


def request_grant_change(ctx: Context, args: GrantChange) -> dict[str, object]:
    session = ctx.session
    _begin_audited_operation(session)
    student = _actor(ctx, STUDENT)
    # Lock the parent even on first grant, when there is no grant row to lock.
    sub = session.scalar(
        select(Submission)
        .join(User, User.id == Submission.student_id)
        .where(
            Submission.id == args.submission_id,
            Submission.student_id == student.id,
            User.role == "student",
            User.enabled == 1,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if sub is None:
        raise HTTPException(404, "本人工作稿不存在")
    if args.expected_version is not None and args.expected_version != sub.lock_version:
        raise HTTPException(409, "工作稿版本已变化，请重新确认")
    grant = session.scalar(
        select(SubmissionGrant)
        .where(
            SubmissionGrant.student_id == student.id,
            SubmissionGrant.submission_id == sub.id,
            SubmissionGrant.delegate_id == args.delegate_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if args.expected_grant_version != (grant.version if grant else 0):
        raise HTTPException(409, "授权版本已变化，请重新确认")
    if grant is None:
        grant = SubmissionGrant(
            student_id=student.id,
            submission_id=sub.id,
            delegate_id=args.delegate_id,
            version=0,
        )
    if args.action == "grant":
        _set_consent(ctx, sub, grant, args)
        action = "grant.updated" if grant.version else "grant.issued"
    else:
        if grant.revoked_at:
            raise HTTPException(409, "授权已撤回")
        grant.revoked_at = now()
        action = "grant.revoked"
    grant.updated_at = now()
    grant.version += 1
    audit = Audit(actor_id=student.id, action=action, object_id=sub.id)
    session.add_all([grant, audit])
    _record(session, grant, audit, sub.lock_version)
    return _describe(grant, sub, args.action == "grant")


def _authorize(
    ctx: Context, args: Delegated, capability: Capability
) -> tuple[SubmissionGrant, User, Submission]:
    _begin_audited_operation(ctx.session)
    actor = _actor(ctx, STAFF)
    target = (
        SubmissionGrant.id == args.grant_id,
        SubmissionGrant.delegate_id == actor.id,
        SubmissionGrant.submission_id == args.submission_id,
    )
    # As in request_grant_change, lock the submission before locking consent.
    # SQLite has already taken its write lock in _begin_audited_operation.
    if ctx.session.get_bind().dialect.name != "sqlite":
        locked = ctx.session.scalar(
            select(Submission.id)
            .join(SubmissionGrant, SubmissionGrant.submission_id == Submission.id)
            .where(*target)
            .with_for_update(of=Submission)
        )
        if locked is None:
            raise HTTPException(404, "代办授权不存在或已失效")
    row = ctx.session.execute(
        _live_grants()
        .where(
            *target,
            Submission.current_version_id.is_not_distinct_from(
                SubmissionGrant.draft_version_id
            ),
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "代办授权不存在或已失效")
    grant, student, sub = row
    if grant.version != args.expected_grant_version:
        raise HTTPException(409, "授权版本已变化，请重新确认")
    if grant.expires_at <= now() or capability not in grant.capabilities:
        raise HTTPException(403, "缺少当前操作的有效授权")
    if not _can_edit(ctx.session, sub):
        raise HTTPException(409, "当前工作稿已不可办理")
    return grant, student, sub


class _Draft(BaseModel):
    form: dict[str, JsonValue] = Field(default_factory=dict)
    file_ids: list[str] = Field(default_factory=list)
    file_roles: dict[str, str] = Field(default_factory=dict)
    reference_ids: list[str] = Field(default_factory=list)


class _Detail(BaseModel):
    draft: _Draft


def get_delegated_submission(ctx: Context, args: Delegated) -> dict[str, object]:
    grant, student, sub = _authorize(ctx, args, "view")
    detail = domain_submissions.get_submission(
        replace(ctx, user=student), SubmissionId(submission_id=sub.id)
    )
    draft = _Detail.model_validate(detail).draft
    # The owner service also returns history and unrelated uploads. Expose only the current draft.
    files = ctx.session.scalars(
        select(File).where(
            File.id.in_(draft.file_ids),
            File.owner_id == student.id,
            File.submission_id == sub.id,
        )
    ).all()
    if len(files) != len(set(draft.file_ids)) or set(draft.file_roles) - set(
        draft.file_ids
    ):
        raise HTTPException(422, "工作稿附件不可用或无权引用")
    audit = Audit(actor_id=ctx.user.id, action="grant.view", object_id=sub.id)
    ctx.session.add(audit)
    _record(ctx.session, grant, audit, sub.lock_version)
    return {
        **_describe(grant, sub, True),
        "kind": sub.kind,
        "draft": draft.model_dump(),
        "files": [
            {"id": f.id, "name": f.name, "media_type": f.media_type, "size": f.size}
            for f in files
        ],
    }


def _write_draft(
    ctx: Context, args: DelegatedSave | DelegatedSubmit
) -> dict[str, object]:
    saving = isinstance(args, DelegatedSave)
    grant, student, sub = _authorize(ctx, args, "fill" if saving else "submit")
    expected = args.expected_lock_version
    if sub.lock_version != expected:
        raise HTTPException(409, "工作稿版本已变化，请重新确认")
    action = "draft.saved" if saving else "version.submitted"
    audits: list[Audit] = []

    def attribute_actor(_session: Session, instance: object) -> None:
        if (
            isinstance(instance, Audit)
            and instance.action == action
            and instance.actor_id == student.id
        ):
            instance.actor_id = ctx.user.id
            audits.append(instance)

    # The owner API commits draft saves. Keep that commit inside a savepoint and
    # attribute only the audit created by this call, before it is flushed.
    with ctx.session.begin_nested():
        with (
            Session(
                ctx.session.connection(),
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as work,
            work.begin(),
        ):
            event.listen(work, "after_attach", attribute_actor)
            owner = replace(ctx, session=work, user=student)
            try:
                if isinstance(args, DelegatedSave):
                    result = domain_submissions.save_draft(
                        owner,
                        body_without(
                            domain_submissions.SaveDraft,
                            args,
                            "grant_id",
                            "expected_grant_version",
                        ),
                    )
                else:
                    result = domain_submissions.submit_for_review(
                        owner,
                        body_without(
                            domain_submissions.SubmitForReview,
                            args,
                            "grant_id",
                            "expected_grant_version",
                        ),
                    )
            except CommandError as exc:
                raise HTTPException(exc.status_code, exc.detail) from None
        if len(audits) != 1:
            raise HTTPException(500, "代办审计记录缺失")
        _record(ctx.session, grant, audits[0], expected)
        ctx.session.refresh(sub)
        return {
            **_result.validate_python(result),
            "submission_id": sub.id,
            "student_id": student.id,
            "delegate_id": grant.delegate_id,
            "grant_id": grant.id,
            "grant_version": grant.version,
        }


TOOLS: tuple[Tool, ...] = (
    tool(
        "list_grants",
        "学生查看本人的授权与撤回记录，教师和管理人员查看本人当前可代办的工作稿及版本。",
        PARTICIPANTS,
        GrantList,
        list_grants,
    ),
    tool(
        "request_grant_change",
        "学生确认授予、替换或撤回单份工作稿的限时代办权限。grant 提供完整权限列表，view 代看、fill 代填、submit 代交，各自独立。revoke 撤回全部。",
        STUDENT,
        GrantChange,
        request_grant_change,
        confirm=True,
    ),
    tool(
        "get_delegated_submission",
        "凭 view 授权读取学生当前工作稿和已选附件清单。",
        STAFF,
        Delegated,
        get_delegated_submission,
    ),
    tool(
        "save_delegated_draft",
        "凭 fill 授权按 expected_version 代填完整工作稿，附件必须属于该学生的这份申报。",
        STAFF,
        DelegatedSave,
        _write_draft,
        write=True,
    ),
    tool(
        "submit_delegated_for_review",
        "凭 submit 授权确认并正式代交指定版本的工作稿，代交前重验授权和附件。",
        STAFF,
        DelegatedSubmit,
        _write_draft,
        confirm=True,
    ),
)
