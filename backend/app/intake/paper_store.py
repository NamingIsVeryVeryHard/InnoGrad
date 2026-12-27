"""Persistence and per-student identity matching for paper intake."""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import ForeignKey, Index, String, select, update
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from ..db import (
    Archive,
    AttachmentAnalysis,
    Base,
    File,
    Submission,
    Supervision,
    User,
    Version,
)
from ..mcp.contracts import Context
from ..submissions.attachment_analysis import attachment_candidates
from .paper_evidence import Evidence, Source, Value, doi, link, normalized, string

OBJECT_DICT = TypeAdapter(dict[str, object])
STRING_LIST = TypeAdapter(list[str])


class PaperIntakeAlias(Base):
    __tablename__ = "paper_intake_aliases"
    __table_args__ = (Index("ix_paper_intake_aliases_submission", "submission_id"),)

    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    alias: Mapped[str] = mapped_column(String(64), primary_key=True)
    submission_id: Mapped[str] = mapped_column(
        ForeignKey("submissions.id"), primary_key=True
    )


class PaperIntakeState(Base):
    __tablename__ = "paper_intake_states"

    submission_id: Mapped[str] = mapped_column(
        ForeignKey("submissions.id"), primary_key=True
    )
    data: Mapped[dict[str, object]] = mapped_column(JSON)


class PaperIntakePending(Base):
    """Server-only material references for an item that cannot yet bind a draft."""

    __tablename__ = "paper_intake_pending"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    data: Mapped[dict[str, object]] = mapped_column(JSON)


class Memory(BaseModel):
    lock_version: int = 0
    form: dict[str, object] = Field(default_factory=dict)
    protected: list[str] = Field(default_factory=list)
    file_ids: list[str] = Field(default_factory=list)
    removed_file_ids: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    uploads: dict[str, str] = Field(default_factory=dict)
    conflicts: dict[str, list[Value]] = Field(default_factory=dict)


def object_dict(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return OBJECT_DICT.validate_python(value)
    return {}


def json_field(row: Submission | Version, field: str) -> dict[str, object]:
    """Validate the untyped legacy ORM JSON columns at the module boundary."""
    return object_dict(getattr(row, field))


def draft_of(sub: Submission) -> dict[str, object]:
    return json_field(sub, "draft")


def form_of(sub: Submission) -> dict[str, object]:
    return object_dict(draft_of(sub).get("form"))


def effective_form(ctx: Context, sub: Submission) -> dict[str, object]:
    if sub.status == "archived" and sub.effective_archive_id:
        archive = ctx.session.get(Archive, sub.effective_archive_id)
        if (
            archive
            and (version := ctx.session.get(Version, archive.version_id))
            and version.submission_id == sub.id
        ):
            return object_dict(json_field(version, "snapshot").get("form"))
    return form_of(sub)


def lock_student(ctx: Context) -> None:
    # The UPDATE serializes matching and creation for this student on SQLite and
    # PostgreSQL. The existing draft lock still guards concurrent portal edits.
    current = ctx.session.scalar(
        update(User)
        .where(User.id == ctx.user.id, User.role == "student", User.enabled == 1)
        .values(enabled=User.enabled)
        .returning(User.id)
    )
    if current is None:
        raise HTTPException(403, "仅启用的学生账号可办理本人论文申报")


def reviewers(ctx: Context) -> list[str]:
    instant = datetime.now(UTC).isoformat()
    return list(
        ctx.session.scalars(
            select(User.id)
            .join(Supervision, Supervision.teacher_id == User.id)
            .where(
                Supervision.student_id == ctx.user.id,
                User.role == "teacher",
                User.enabled == 1,
                Supervision.valid_from <= instant,
                (Supervision.valid_to.is_(None)) | (Supervision.valid_to > instant),
            )
            .order_by(User.id)
        )
    )


def own_submission(ctx: Context, submission_id: str) -> Submission:
    row = ctx.session.scalar(
        select(Submission)
        .where(
            Submission.id == submission_id,
            Submission.student_id == ctx.user.id,
            Submission.kind == "paper",
        )
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404, "论文申报不存在")
    return row


def identities(form: Mapping[str, object]) -> set[str]:
    keys: set[str] = set()
    if title := normalized(string(form.get("title"))):
        keys.add("title:" + title)
    for field in ("doi", "article_url"):
        if identifier := doi(form.get(field)):
            keys.add("doi:" + identifier)
    if url := link(form.get("article_url")):
        parts = urlsplit(url)
        canonical = urlunsplit(
            (parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, "")
        )
        keys.add("url:" + canonical)
    return keys


def sources_identities(sources: Sequence[Source]) -> set[str]:
    return {
        alias
        for source in sources
        for item in source.evidence
        for alias in identities({item.field: item.value})
    }


def _index_key(alias: str) -> str:
    return hashlib.sha256(alias.encode()).hexdigest()


def matches(
    ctx: Context, sources: Sequence[Source], keys: set[str]
) -> list[Submission]:
    identifiers = {_index_key(key) for key in keys}
    aliases = select(PaperIntakeAlias.submission_id).where(
        PaperIntakeAlias.student_id == ctx.user.id,
        PaperIntakeAlias.alias.in_(identifiers),
    )
    duplicates = select(File.submission_id).where(
        File.owner_id == ctx.user.id,
        File.sha256.in_({source.sha256 for source in sources}),
    )
    indexed = set(ctx.session.scalars(aliases)) | set(ctx.session.scalars(duplicates))
    rows = ctx.session.scalars(
        select(Submission)
        .where(Submission.student_id == ctx.user.id, Submission.kind == "paper")
        .order_by(Submission.id)
        .execution_options(populate_existing=True)
    )
    # Older portal drafts and frozen records are mapped on first use.
    return [
        row
        for row in rows
        if row.id in indexed or keys & identities(effective_form(ctx, row))
    ]


def index(ctx: Context, sub: Submission, keys: set[str]) -> None:
    known = set(
        ctx.session.scalars(
            select(PaperIntakeAlias.alias).where(
                PaperIntakeAlias.student_id == ctx.user.id,
                PaperIntakeAlias.submission_id == sub.id,
            )
        )
    )
    ctx.session.add_all(
        PaperIntakeAlias(student_id=ctx.user.id, submission_id=sub.id, alias=key)
        for alias in keys
        if (key := _index_key(alias)) not in known
    )


def memory(ctx: Context, sub: Submission) -> Memory:
    row = ctx.session.get(PaperIntakeState, sub.id)
    return Memory.model_validate(row.data) if row else Memory()


def persist(
    ctx: Context,
    sub: Submission,
    draft: dict[str, object],
    reviewer: str,
    saved: Memory,
) -> bool:
    changed = draft != draft_of(sub) or reviewer != sub.reviewer_id
    if changed:
        version = ctx.session.scalar(
            update(Submission)
            .where(
                Submission.id == sub.id,
                Submission.student_id == ctx.user.id,
                Submission.kind == "paper",
                Submission.status.in_(("draft", "returned")),
                Submission.lock_version == sub.lock_version,
            )
            .values(
                draft=draft, reviewer_id=reviewer, lock_version=sub.lock_version + 1
            )
            .returning(Submission.lock_version)
            .execution_options(synchronize_session="fetch")
        )
        if version is None:
            raise HTTPException(409, "工作稿已变化，请刷新后重试")
        saved.lock_version = version
    else:
        saved.lock_version = sub.lock_version
    row = ctx.session.get(PaperIntakeState, sub.id)
    if row is None:
        row = PaperIntakeState(submission_id=sub.id)
        ctx.session.add(row)
    row.data = saved.model_dump(mode="json")
    index(ctx, sub, identities(saved.form))
    ctx.session.flush()
    return changed


def _attachment_path(root: Path, key: str) -> Path:
    path = (root / key).resolve()
    if path.parent != root.resolve():
        raise HTTPException(422, "附件路径无效")
    return path


def verified_bytes(root: Path, key: str, expected_sha256: str) -> bytes:
    try:
        data = _attachment_path(root, key).read_bytes()
    except OSError as exc:
        raise HTTPException(422, "附件不可用") from exc
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise HTTPException(422, "附件完整性检查失败")
    return data


def bind_files(
    ctx: Context,
    sub: Submission,
    sources: list[Source],
    removed_file_ids: set[str],
) -> dict[str, File]:
    ready = {
        row.sha256: row
        for row in ctx.session.scalars(
            select(File)
            .where(
                File.submission_id == sub.id,
                File.owner_id == ctx.user.id,
                File.status == "ready",
            )
            .order_by(File.id)
        )
    }
    bindings: dict[str, File] = {}
    for source in sources:
        row = ready.get(source.sha256)
        if row is None:
            data = verified_bytes(ctx.root, source.storage_key, source.sha256)
            if len(data) != source.size:
                raise HTTPException(422, "附件完整性检查失败")
            # A deterministic copy survives removal of the intake upload. Retrying
            # after a DB rollback can reuse the same immutable destination.
            key = str(
                uuid5(NAMESPACE_URL, f"innograd:paper:{ctx.user.id}:{source.sha256}")
            )
            path = _attachment_path(ctx.root, key)
            if path.exists():
                verified_bytes(ctx.root, key, source.sha256)
            else:
                tmp = ctx.root / str(uuid4())
                try:
                    _ = tmp.write_bytes(data)
                    tmp.replace(path)
                finally:
                    tmp.unlink(missing_ok=True)
            row = File(
                id=str(uuid4()),
                owner_id=ctx.user.id,
                submission_id=sub.id,
                name=source.name,
                media_type=source.media_type,
                storage_key=key,
                sha256=source.sha256,
                size=source.size,
            )
            ctx.session.add(row)
            ctx.session.flush()
            ready[source.sha256] = row
        parsed = source.blocks
        if parsed and ctx.session.get(AttachmentAnalysis, row.id) is None:
            ctx.session.add(
                AttachmentAnalysis(
                    file_id=row.id,
                    status="ready",
                    candidates=attachment_candidates(
                        "paper", parsed, ctx.user.name, False
                    ),
                    blocks=[
                        {**block.model_dump(), "file_id": row.id} for block in parsed
                    ],
                )
            )
        if row.id not in removed_file_ids:
            bindings[source.file_id] = row
    return bindings
