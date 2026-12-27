"""Persistent state and authorization for intake batches."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import (
    JSON,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from ..db import Base, Supervision, User
from ..mcp.contracts import STAFF, STUDENT, Context

Purpose = Literal["auto", "student_records", "paper", "preview", "portfolio"]
ItemStatus = Literal["done", "skipped", "needs_input", "failed"]
IntakeId = Annotated[str, Field(min_length=1, max_length=36)]
INTAKE_ROLES = STAFF | STUDENT
MAX_FILES = 30
MAX_PORTFOLIO_FILES = 100
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_UPLOAD_SIZE = 200 * 1024 * 1024


def instant() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def current_scope(session: Session, user: User) -> set[str]:
    from .students import StudentRecord, StudentRecordSupervision

    if user.role not in STAFF:
        return set()
    now = instant()
    scope = set(
        session.scalars(
            select(Supervision.student_id)
            .join(User, User.id == Supervision.student_id)
            .where(
                Supervision.teacher_id == user.id,
                Supervision.valid_from <= now,
                Supervision.valid_to.is_(None) | (Supervision.valid_to > now),
                User.enabled != 0,
                User.role == "student",
            )
        )
    )
    unbound = session.scalars(
        select(StudentRecordSupervision.student_id)
        .join(StudentRecord, StudentRecord.id == StudentRecordSupervision.student_id)
        .where(
            StudentRecord.user_id.is_(None),
            StudentRecordSupervision.teacher_id == user.id,
            StudentRecordSupervision.valid_from <= now,
            StudentRecordSupervision.valid_to.is_(None)
            | (StudentRecordSupervision.valid_to > now),
        )
    )
    scope.update("record:" + ident for ident in unbound)
    return scope


def covers_scope(
    session: Session, owner_id: str, current: set[str], required: Iterable[str]
) -> bool:
    missing = set(required) - current
    if not missing:
        return True
    if any(not key.startswith("record:") for key in missing):
        return False

    from .portfolio_db import PortfolioProfileEffect
    from .students import StudentRecord

    # Binding changes the scope identifier. Undo can remove a new, untouched
    # record that was in the snapshot of a different batch by this same owner.
    ids = {key.removeprefix("record:") for key in missing}
    accounts = session.execute(
        select(StudentRecord.id, StudentRecord.user_id).where(StudentRecord.id.in_(ids))
    )
    for record_id, account_id in accounts:
        if account_id is None or account_id not in current:
            return False
        ids.remove(record_id)
    if ids:
        removed = session.scalars(
            select(PortfolioProfileEffect.student_id).where(
                PortfolioProfileEffect.student_id.in_(ids),
                PortfolioProfileEffect.actor_id == owner_id,
                PortfolioProfileEffect.created.is_(True),
                PortfolioProfileEffect.reverted_at.is_not(None),
            )
        )
        ids.difference_update(removed)
    return not ids


def authorized(user: User | None, owner_id: str, owner_role: str) -> bool:
    return bool(
        user
        and user.enabled
        and user.id == owner_id
        and user.role == owner_role
        and user.role in INTAKE_ROLES
    )


@dataclass(frozen=True, kw_only=True)
class IntakeContext(Context):
    purpose: Purpose
    retry_keys: tuple[str, ...] = ()


class IntakeUpload(Base):
    __tablename__ = "intake_uploads"
    __table_args__ = (Index("ix_intake_uploads_owner", "owner_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    owner_role: Mapped[str] = mapped_column(String(30))
    scope_ids: Mapped[list[str]] = mapped_column(JSON)
    manifest: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    created_at: Mapped[str] = mapped_column(String(40), default=instant)
    updated_at: Mapped[str] = mapped_column(String(40), default=instant)


class IntakeFile(Base):
    __tablename__ = "intake_files"
    __table_args__ = (
        UniqueConstraint("upload_id", "name", "sha256"),
        Index("ix_intake_files_upload", "upload_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    upload_id: Mapped[str] = mapped_column(ForeignKey("intake_uploads.id"))
    name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(100))
    storage_key: Mapped[str] = mapped_column(String(36), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(String(40), default=instant)
    blocks: Mapped[list[dict[str, object]] | None] = mapped_column(
        JSON(none_as_null=True), deferred=True
    )
    analysis_error: Mapped[str | None] = mapped_column(Text)


class IntakeJob(Base):
    __tablename__ = "intake_jobs"
    __table_args__ = (
        UniqueConstraint("upload_id", "selection_digest"),
        Index("ix_intake_jobs_owner_created", "owner_id", "created_at", "id"),
        Index("ix_intake_jobs_claim", "status", "lease_until", "created_at", "id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    upload_id: Mapped[str] = mapped_column(ForeignKey("intake_uploads.id"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    owner_role: Mapped[str] = mapped_column(String(30))
    scope_ids: Mapped[list[str]] = mapped_column(JSON)
    purpose: Mapped[Purpose] = mapped_column(String(20))
    selection_digest: Mapped[str] = mapped_column(String(64))
    file_ids: Mapped[list[str]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    version: Mapped[int] = mapped_column(Integer, default=1)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    processed_files: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[str | None] = mapped_column(String(40))
    execution_token: Mapped[str | None] = mapped_column(String(64))
    retry_keys: Mapped[list[str]] = mapped_column(JSON, default=list)
    resolution_key: Mapped[str | None] = mapped_column(String(300))
    resolution_answer: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    created_at: Mapped[str] = mapped_column(String(40), default=instant)
    updated_at: Mapped[str] = mapped_column(String(40), default=instant)


class IntakeItem(Base):
    __tablename__ = "intake_items"

    job_id: Mapped[str] = mapped_column(ForeignKey("intake_jobs.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    status: Mapped[ItemStatus] = mapped_column(String(20))
    summary: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, object]] = mapped_column(JSON)
    source_ids: Mapped[list[str]] = mapped_column(JSON)
    receipt_id: Mapped[str] = mapped_column(String(36))
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[str] = mapped_column(String(40), default=instant)
    updated_at: Mapped[str] = mapped_column(String(40), default=instant)


class IntakeReceipt(Base):
    __tablename__ = "intake_receipts"
    __table_args__ = (UniqueConstraint("job_id", "version", "key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("intake_jobs.id"))
    key: Mapped[str] = mapped_column(String(300))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[ItemStatus] = mapped_column(String(20))
    summary: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, object]] = mapped_column(JSON)
    source_ids: Mapped[list[str]] = mapped_column(JSON)
    answer: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[str] = mapped_column(String(40), default=instant)


class IntakeDownload(Base):
    __tablename__ = "intake_downloads"
    __table_args__ = (Index("ix_intake_downloads_expiry", "expires_at"),)

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    owner_role: Mapped[str] = mapped_column(String(30))
    file_id: Mapped[str] = mapped_column(String(36))
    expires_at: Mapped[str] = mapped_column(String(40))
