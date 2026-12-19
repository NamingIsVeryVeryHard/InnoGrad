"""Account-owned sessions persisted alongside their query state."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session, defer

from ..db import AgentRun, Audit, QueryConversation, User, now, uid
from ..teacher_agent.contract import ConcurrencyConflictError, TeacherAgentError
from ..teacher_agent.privacy import prepare_question
from ..teacher_agent.queries import roster
from ..teacher_agent.query_runs import owned_record, query_scope
from .runs import ACTIVE

SessionStatus = Literal["active", "archived"]


class _SessionChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    expected_lock_version: int = Field(strict=True, ge=0)


class RenameSession(_SessionChange):
    title: str = Field(min_length=1, max_length=80)


class SetSessionStatus(_SessionChange):
    status: SessionStatus


SessionChange = RenameSession | SetSessionStatus


def _safe_title(session, visible, title):
    if not title:
        return None
    cleaned, selected = prepare_question(title, roster(session, visible))
    return None if selected else cleaned


def create_session(session: Session, user: User, *, domain: str, title: str | None) -> QueryConversation:
    visible, digest = query_scope(session, user)
    default_title = "奖学金查询" if domain == "scholarship" else "成果查询"
    timestamp = now()
    row = QueryConversation(
        id=uid(), teacher_id=user.id, title=_safe_title(session, visible, title) or default_title,
        active_domain=domain, scope_digest_snapshot=digest, scope_size_snapshot=len(visible),
        turn_count=0, lock_version=0, status="active", created_at=timestamp, updated_at=timestamp,
    )
    session.add(row)
    session.add(Audit(actor_id=user.id, action="teacher_agent.create", object_id=row.id))
    return row


def list_sessions(session: Session, user: User, *, status: SessionStatus, limit: int, offset: int):
    return session.scalars(
        select(QueryConversation)
        .options(defer(QueryConversation.turns_json), defer(QueryConversation.active_query_spec))
        .where(QueryConversation.teacher_id == user.id, QueryConversation.status == status)
        .order_by(QueryConversation.updated_at.desc(), QueryConversation.id).limit(limit).offset(offset)
    )


def archive_session(session: Session, user: User, conversation_id: str) -> None:
    row = owned_record(session, user, QueryConversation, conversation_id)
    _apply(session, user, row, SetSessionStatus(expected_lock_version=row.lock_version, status="archived"))


def update_session(session: Session, user: User, conversation_id: str, change: SessionChange) -> QueryConversation:
    row = owned_record(session, user, QueryConversation, conversation_id)
    return _apply(session, user, row, change)


def _apply(session: Session, user: User, row: QueryConversation, change: SessionChange) -> QueryConversation:
    if row.lock_version != change.expected_lock_version:
        raise ConcurrencyConflictError("对话已变化，请刷新后重试")

    busy = select(AgentRun.key).where(
        AgentRun.user_id == user.id, AgentRun.conversation_id == row.id, AgentRun.status.in_(ACTIVE),
    ).exists()
    if isinstance(change, RenameSession):
        visible, _ = query_scope(session, user)
        title = _safe_title(session, visible, change.title)
        if not title:
            raise TeacherAgentError("对话标题不能包含学生身份信息")
        values = {"title": title}
        action = "rename"
    else:
        if change.status == row.status:
            if session.scalar(select(busy)):
                raise ConcurrencyConflictError("对话正在执行，请稍后重试")
            return row
        if change.status == "active" and query_scope(session, user)[1] != row.scope_digest_snapshot:
            raise ConcurrencyConflictError("查询范围已变更，无法恢复对话")
        values = {"status": change.status}
        action = "archive" if change.status == "archived" else "restore"

    changed = session.execute(
        update(QueryConversation).where(
            QueryConversation.teacher_id == user.id, QueryConversation.id == row.id,
            QueryConversation.lock_version == change.expected_lock_version, QueryConversation.status == row.status,
            ~busy,
        ).values(**values, lock_version=change.expected_lock_version + 1, updated_at=now())
    )
    if changed.rowcount != 1:
        raise ConcurrencyConflictError("对话正在执行或已变化，请刷新后重试")
    session.add(Audit(actor_id=user.id, action=f"teacher_agent.{action}", object_id=row.id))
    return row
