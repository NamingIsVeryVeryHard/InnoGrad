"""Durable person-level source links and unresolved intake questions."""

from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import JSON, ForeignKey, Index, String, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from ..db import Base
from ..mcp.contracts import Context
from .roster_read import Evidence


class StudentRecordSource(Base):
    __tablename__ = "student_record_sources"
    __table_args__ = (
        UniqueConstraint("student_id", "sha256"),
        Index("ix_student_record_sources_student", "student_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("student_records.id"))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    file_id: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[list[dict[str, object]]] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40))


class StudentIntakeIssue(Base):
    __tablename__ = "student_intake_issues"
    __table_args__ = (
        Index(
            "ix_student_intake_issues_unmatched",
            "actor_id",
            "student_number",
            "reason",
            "resolved_id",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    student_number: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(40))
    evidence: Mapped[list[dict[str, object]]] = mapped_column(JSON)
    resolved_id: Mapped[str | None] = mapped_column(ForeignKey("student_records.id"))
    created_at: Mapped[str] = mapped_column(String(40))


def student_evidence(session: Session, student_id: str) -> list[dict[str, object]]:
    """A shared roster may expose only this student's accepted, attributed fields."""
    sources = session.scalars(
        select(StudentRecordSource)
        .where(StudentRecordSource.student_id == student_id)
        .order_by(StudentRecordSource.created_at.desc(), StudentRecordSource.id)
        .limit(20)
    )
    return [
        {key: value for key, value in item.items() if key not in ("actor_id", "sha256")}
        for source in sources
        for item in source.evidence
        if item.get("field") not in ("teacher", "unit", "document")
    ][:200]


def _link_id(student_id: str, reference: Evidence) -> str:
    if reference.method in ("csv", "xlsx"):
        return f"roster:{reference.sha256}:{student_id}"
    # A single unsplit document cannot be claimed by two students.
    return f"document:{reference.sha256}"


def document_owner(session: Session, digest: str) -> str | None:
    return session.scalar(
        select(StudentRecordSource.student_id).where(
            StudentRecordSource.id == f"document:{digest}",
        )
    )


def add_sources(
    ctx: Context,
    student_id: str,
    evidence: list[dict[str, object]],
    references: list[Evidence],
) -> int:
    by_digest: dict[str, list[dict[str, object]]] = defaultdict(list)
    for item in evidence:
        by_digest[str(item["sha256"])].append(item)
    insert = (
        pg_insert
        if ctx.session.get_bind().dialect.name == "postgresql"
        else sqlite_insert
    )
    added = 0
    for digest, reference in sorted({ref.sha256: ref for ref in references}.items()):
        key = _link_id(student_id, reference)
        written = ctx.session.scalar(
            insert(StudentRecordSource)
            .values(
                id=key,
                student_id=student_id,
                actor_id=ctx.user.id,
                sha256=digest,
                file_id=reference.file_id,
                evidence=by_digest[digest],
                created_at=datetime.now(UTC).isoformat(),
            )
            .on_conflict_do_nothing()
            .returning(StudentRecordSource.id)
        )
        if written is None:
            previous = ctx.session.get(StudentRecordSource, key)
            if previous is None or previous.student_id != student_id:
                raise HTTPException(409, "材料已关联其他档案，请核对归属")
        else:
            added += 1
    return added


def remember_issue(
    ctx: Context,
    key: str,
    reason: str,
    number: str | None,
    references: list[Evidence],
) -> tuple[str, bool]:
    digests = sorted({ref.sha256 for ref in references})
    fingerprint = "\n".join([ctx.user.id, key, reason, *digests])
    issue_id = sha256(fingerprint.encode()).hexdigest()
    insert = (
        pg_insert
        if ctx.session.get_bind().dialect.name == "postgresql"
        else sqlite_insert
    )
    created = ctx.session.scalar(
        insert(StudentIntakeIssue)
        .values(
            id=issue_id,
            actor_id=ctx.user.id,
            student_number=number,
            reason=reason,
            evidence=[item.model_dump(exclude_none=True) for item in references],
            created_at=datetime.now(UTC).isoformat(),
        )
        .on_conflict_do_nothing()
        .returning(StudentIntakeIssue.id)
    )
    return issue_id, created is not None


def corrected_source(
    ctx: Context, student_id: str, issue: StudentIntakeIssue
) -> str | None:
    """Only a later, accepted roster can supersede disputed rows without linking them."""
    return ctx.session.scalar(
        select(StudentRecordSource.file_id)
        .where(
            StudentRecordSource.student_id == student_id,
            StudentRecordSource.actor_id == ctx.user.id,
            StudentRecordSource.id.startswith("roster:"),
            StudentRecordSource.created_at > issue.created_at,
            StudentRecordSource.sha256.not_in(
                [item["sha256"] for item in issue.evidence]
            ),
        )
        .order_by(StudentRecordSource.created_at.desc())
        .limit(1)
    )


def unmatched_documents(ctx: Context, number: str) -> list[StudentIntakeIssue]:
    return list(
        ctx.session.scalars(
            select(StudentIntakeIssue)
            .where(
                StudentIntakeIssue.actor_id == ctx.user.id,
                StudentIntakeIssue.student_number == number,
                StudentIntakeIssue.reason == "await_roster",
                StudentIntakeIssue.resolved_id.is_(None),
            )
            .order_by(StudentIntakeIssue.id)
            .limit(32)
            .with_for_update()
        )
    )
