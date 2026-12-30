"""Lease one intake task, parse outside transactions and fence all writes."""

import csv
import logging
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError
from pypdf.errors import PyPdfError
from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.orm import Session, aliased, sessionmaker

from ..db import Audit, User
from .batches import (
    IntakeContext,
    IntakeFile,
    IntakeItem,
    IntakeJob,
    IntakeReceipt,
    IntakeUpload,
    authorized,
    covers_scope,
    current_scope,
    instant,
)
from .batches_parsing import Original, parse_original
from .contracts import Material, Outcome, Processor, Resolver

LEASE = timedelta(minutes=10)
MAX_ATTEMPTS = 3
_CASE_IDS = TypeAdapter(list[str])
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Claim:
    job_id: str
    token: str
    file_ids: list[str]
    resolving: bool
    attempt: int


def _deadline() -> str:
    return (datetime.now(UTC) + LEASE).isoformat(timespec="microseconds")


def _selected_files(session: Session, job: IntakeJob) -> list[str]:
    if job.resolution_key is not None:
        keys = [job.resolution_key]
    elif job.retry_keys:
        keys = job.retry_keys
    else:
        return job.file_ids
    references = session.scalars(
        select(IntakeItem.source_ids).where(
            IntakeItem.job_id == job.id, IntakeItem.key.in_(keys)
        )
    )
    selected = {ident for group in references for ident in group}
    return [ident for ident in job.file_ids if ident in selected]


def _claim(session: Session) -> Claim | None:
    now = instant()
    active = aliased(IntakeJob)
    busy = (
        select(active.id)
        .where(
            active.owner_id == IntakeJob.owner_id,
            active.status == "running",
            active.lease_until > now,
        )
        .exists()
    )
    available = or_(
        IntakeJob.status == "queued",
        and_(IntakeJob.status == "running", IntakeJob.lease_until <= now),
    )
    candidate = session.scalar(
        select(IntakeJob.id)
        .where(available, ~busy)
        .order_by(
            case((IntakeJob.purpose == "paper", 0), else_=1),
            IntakeJob.created_at,
            IntakeJob.id,
        )
        .limit(1)
    )
    if candidate is None:
        return None
    token = secrets.token_hex(24)
    job = session.scalar(
        update(IntakeJob)
        .where(IntakeJob.id == candidate, available, ~busy)
        .values(
            status="running",
            lease_until=_deadline(),
            execution_token=token,
            version=IntakeJob.version + 1,
            attempts=IntakeJob.attempts + 1,
            updated_at=now,
            processed_files=0,
        )
        .returning(IntakeJob)
        .execution_options(synchronize_session=False)
    )
    if job is None:
        return None
    selected = _selected_files(session, job)
    job.processed_files = len(job.file_ids) - len(selected)
    return Claim(
        job.id,
        token,
        selected,
        job.resolution_key is not None,
        job.attempts,
    )


def _finish(job: IntakeJob, status: str) -> None:
    job.status = status
    job.updated_at = instant()
    job.version += 1
    job.execution_token = None
    job.lease_until = None
    job.resolution_key = None
    job.resolution_answer = None
    job.retry_keys = []


def _fenced(session: Session, claim: Claim) -> tuple[IntakeJob, User] | None:
    # Acquire the row for this write before invoking any business command.
    job = session.scalar(
        update(IntakeJob)
        .where(
            IntakeJob.id == claim.job_id,
            IntakeJob.status == "running",
            IntakeJob.execution_token == claim.token,
            IntakeJob.lease_until > instant(),
        )
        .values(lease_until=_deadline())
        .returning(IntakeJob)
    )
    if job is None:
        return None
    user = session.get(User, job.owner_id)
    upload = session.get(IntakeUpload, job.upload_id)
    scope: set[str] = current_scope(session, user) if user else set()
    if (
        user is None
        or not authorized(user, job.owner_id, job.owner_role)
        or upload is None
        or upload.owner_id != job.owner_id
        or upload.owner_role != job.owner_role
        or not covers_scope(session, user.id, scope, job.scope_ids + upload.scope_ids)
    ):
        _finish(job, "cancelled")
        session.add(
            Audit(actor_id=job.owner_id, action="intake.revoked", object_id=job.id)
        )
        return None
    if scope != set(job.scope_ids):
        job.scope_ids = sorted(scope)
    return job, user


def _original(session: Session, claim: Claim, file_id: str) -> Original | None:
    locked = _fenced(session, claim)
    if locked is None:
        return None
    job, _ = locked
    row = session.get(IntakeFile, file_id)
    if row is None or row.upload_id != job.upload_id or file_id not in job.file_ids:
        raise ValueError("原件与批次不符")
    return Original(
        row.id,
        row.name,
        row.media_type,
        row.storage_key,
        row.sha256,
        row.size,
        row.blocks,
    )


def _checkpoint(
    session: Session, claim: Claim, original: Original, material: Material | None
) -> bool:
    locked = _fenced(session, claim)
    if locked is None:
        return False
    job, _ = locked
    row = session.get(IntakeFile, original.file_id)
    if (
        row is None
        or row.upload_id != job.upload_id
        or row.sha256 != original.sha256
        or row.storage_key != original.storage_key
        or row.size != original.size
    ):
        raise ValueError("原件记录已变更")
    if material is None:
        row.analysis_error = "无法校验或解析原件，请核对文件完整性、格式和页数后重试"
        row.blocks = None
    else:
        row.analysis_error = None
        if not original.cached:
            row.blocks = [block.model_dump(mode="json") for block in material.blocks]
    job.processed_files += 1
    job.updated_at = instant()
    return True


def _parse(
    factory: sessionmaker[Session], root: Path, claim: Claim
) -> tuple[list[Material], list[Outcome]] | None:
    materials: list[Material] = []
    failures: list[Outcome] = []
    for file_id in claim.file_ids:
        with factory.begin() as session:
            original = _original(session, claim, file_id)
        if not original:
            return None
        try:
            material = parse_original(root, original)
        except (
            ValueError,
            OSError,
            RuntimeError,
            LookupError,
            SyntaxError,
            csv.Error,
            BadZipFile,
            PyPdfError,
        ) as exc:
            logger.warning(
                "Intake parse failed job=%s file=%s error=%s",
                claim.job_id,
                file_id,
                type(exc).__name__,
            )
            material = None
        except Exception as exc:
            logger.exception(
                "intake job_id=%s attempt=%s file_id=%s error=%s",
                claim.job_id,
                claim.attempt,
                file_id,
                type(exc).__name__,
                exc_info=False,
            )
            material = None
        if material is None:
            failures.append(
                Outcome(
                    f"parse:{file_id}",
                    "failed",
                    f"{original.name} 校验或解析失败，请检查原件后重试",
                    {"file_id": file_id, "stage": "parse"},
                )
            )
        else:
            materials.append(material)
        with factory.begin() as session:
            if not _checkpoint(session, claim, original, material):
                return None
    return materials, failures


def _references(outcome: Outcome, sources: list[str]) -> list[str]:
    candidates = outcome.data.get("file_ids")
    selected = [
        ident
        for ident in sources
        if ident in outcome.key
        or ident == outcome.data.get("file_id")
        or ident == outcome.data.get("source_file_id")
        or (isinstance(candidates, list) and ident in candidates)
    ]
    return selected or sources


def record_outcome(
    session: Session,
    job: IntakeJob,
    outcome: Outcome,
    sources: list[str],
    prior: IntakeItem | None = None,
    *,
    receipt_version: int | None = None,
) -> IntakeReceipt:
    receipt_id = str(uuid4())
    now = instant()
    if prior is None:
        prior = IntakeItem(job_id=job.id, key=outcome.key)
        session.add(prior)
    else:
        prior.attempts += 1
    prior.summary = outcome.summary
    prior.data = outcome.data
    prior.status = outcome.status
    prior.receipt_id = receipt_id
    prior.source_ids = sources
    prior.updated_at = now
    receipt = IntakeReceipt(
        id=receipt_id,
        job_id=job.id,
        key=outcome.key,
        version=receipt_version if receipt_version is not None else job.version + 1,
        status=outcome.status,
        summary=outcome.summary,
        data=outcome.data,
        source_ids=sources,
        answer=job.resolution_answer,
        created_at=now,
    )
    session.add(receipt)
    return receipt


def _resolve(
    context: IntakeContext,
    job: IntakeJob,
    resolve: Resolver,
    valid: bool,
) -> None:
    item = context.session.get(IntakeItem, (job.id, job.resolution_key))
    if item is None or item.status != "needs_input" or job.resolution_answer is None:
        raise ValueError("补件目标已变更")
    old = Outcome(item.key, item.status, item.summary, item.data)
    if valid:
        outcome = resolve(context, old, job.resolution_answer)
        if outcome.key != item.key:
            outcome = Outcome(item.key, outcome.status, outcome.summary, outcome.data)
    else:
        outcome = Outcome(item.key, "needs_input", "请核对原件后重新补充", item.data)
    record_outcome(context.session, job, outcome, item.source_ids, item)


def _resolved_case_ids(outcome: Outcome) -> list[str]:
    cases = outcome.data.get("resolved_case_ids")
    if outcome.status != "done" or not cases:
        return []
    try:
        ids = _CASE_IDS.validate_python(cases, strict=True)
    except ValidationError:
        return []
    return [case_id for case_id in ids if case_id.strip()]


def _process(
    context: IntakeContext,
    job: IntakeJob,
    process: Processor,
    materials: list[Material],
    failures: list[Outcome],
) -> dict[str, IntakeReceipt]:
    session = context.session
    outcomes: list[Outcome] = []
    if materials:
        if job.purpose == "preview":
            preview = session.begin_nested()
            try:
                outcomes = process(context, materials, True)
            finally:
                preview.rollback()
        else:
            outcomes = process(context, materials, False)
        if not outcomes:
            raise ValueError("处理器未返回处理项")
    sources = [material.file_id for material in materials]
    old_items = {
        item.key: item
        for item in session.scalars(
            select(IntakeItem).where(IntakeItem.job_id == job.id)
        )
    }
    seen: set[str] = set()
    resolved: dict[str, IntakeReceipt] = {}
    parse_keys = {failure.key for failure in failures}
    for outcome in [*failures, *outcomes]:
        if not outcome.key or len(outcome.key) > 300 or outcome.key in seen:
            raise ValueError("处理项标识无效或重复")
        seen.add(outcome.key)
        previous = old_items.get(outcome.key)
        if previous is not None and outcome.key not in job.retry_keys:
            continue
        refs = _references(
            outcome, job.file_ids if outcome.key in parse_keys else sources
        )
        receipt = record_outcome(session, job, outcome, refs, previous)
        if job.purpose in ("auto", "student_records"):
            for case_id in _resolved_case_ids(outcome):
                resolved.setdefault(case_id, receipt)
    # A successful retry can turn one failed file into many row-level outcomes.
    for key in set(job.retry_keys) - seen:
        prior = old_items[key]
        if prior.data.get("stage") in ("parse", "process"):
            session.delete(prior)
    return resolved


def _aggregate(states: Sequence[str]) -> str:
    if "needs_input" in states:
        return "needs_input"
    if "failed" in states:
        return "partial" if any(s != "failed" for s in states) else "failed"
    return "done" if states else "failed"


class _LostLease(Exception):
    pass


def _sync_resolved_cases(
    session: Session,
    source: IntakeJob,
    scope: set[str],
    resolved: dict[str, IntakeReceipt],
) -> None:
    # Serialize with resolve_item/cancel_job on the old job rows. On SQLite
    # the current worker's fenced UPDATE already holds the writer lock.
    pending = (
        select(IntakeJob, IntakeUpload, IntakeItem)
        .join(IntakeUpload, IntakeUpload.id == IntakeJob.upload_id)
        .join(IntakeItem, IntakeItem.job_id == IntakeJob.id)
        .where(
            IntakeJob.id != source.id,
            IntakeJob.owner_id == source.owner_id,
            IntakeJob.owner_role == source.owner_role,
            IntakeUpload.owner_id == source.owner_id,
            IntakeUpload.owner_role == source.owner_role,
            IntakeJob.purpose.in_(("auto", "student_records")),
            IntakeJob.status == "needs_input",
            IntakeJob.execution_token.is_(None),
            IntakeJob.lease_until.is_(None),
            IntakeJob.resolution_key.is_(None),
            IntakeItem.status == "needs_input",
            IntakeItem.data["case_id"].as_string().in_(list(resolved)),
        )
        .order_by(IntakeJob.id, IntakeItem.key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    changed: dict[str, IntakeJob] = {}
    snapshot = sorted(scope)
    for job, upload, item in session.execute(pending):
        case_id = item.data.get("case_id")
        if not isinstance(case_id, str) or case_id not in resolved:
            continue
        if job.id not in changed:
            if not covers_scope(
                session, job.owner_id, scope, job.scope_ids + upload.scope_ids
            ):
                continue
            job.scope_ids = snapshot
            upload.scope_ids = snapshot
            changed[job.id] = job
        match = resolved[case_id]
        data = {
            **item.data,
            "resolved_by_job_id": source.id,
            "resolved_by_receipt_id": match.id,
        }
        for field in ("student_number", "student_id", "student_record_id", "record_id"):
            value = match.data.get(field)
            if isinstance(value, str) and value:
                data[field] = value
        result = Outcome(item.key, "done", "已通过后续名单自动补全材料归属", data)
        record_outcome(session, job, result, item.source_ids, item)

    if not changed:
        return
    session.flush()
    states: dict[str, list[str]] = {job_id: [] for job_id in changed}
    for job_id, status in session.execute(
        select(IntakeItem.job_id, IntakeItem.status)
        .where(IntakeItem.job_id.in_(list(changed)))
        .distinct()
    ):
        states[job_id].append(status)
    for job in changed.values():
        _finish(job, _aggregate(states[job.id]))
        session.add(
            Audit(
                actor_id=job.owner_id,
                action="intake.case_resolved",
                object_id=job.id,
                result=job.status,
            )
        )


def _complete(
    session: Session,
    job: IntakeJob,
    claim: Claim,
    resolved: dict[str, IntakeReceipt] | None = None,
) -> None:
    session.flush()
    owner = session.get(User, job.owner_id, populate_existing=True)
    if owner is None or not authorized(owner, job.owner_id, job.owner_role):
        raise HTTPException(403, "任务权限已变更")
    scope = current_scope(session, owner)
    if not covers_scope(session, owner.id, scope, job.scope_ids):
        raise HTTPException(403, "任务范围已变更")
    # A roster import can establish new supervision relationships in this transaction.
    if scope != set(job.scope_ids):
        job.scope_ids = sorted(scope)
        upload = session.get_one(IntakeUpload, job.upload_id)
        upload.scope_ids = sorted(scope.union(upload.scope_ids))
    if resolved:
        _sync_resolved_cases(session, job, scope, resolved)
    states = session.scalars(
        select(IntakeItem.status).where(IntakeItem.job_id == job.id)
    ).all()
    # A timeout in a business command must roll back its writes as well as its receipt.
    current = session.scalar(
        select(IntakeJob.id).where(
            IntakeJob.id == job.id,
            IntakeJob.status == "running",
            IntakeJob.execution_token == claim.token,
            IntakeJob.lease_until > instant(),
        )
    )
    if current is None:
        raise _LostLease
    status = _aggregate(states)
    if job.purpose == "portfolio" and status == "done" and "done" not in states:
        status = "applied"
    _finish(job, status)
    session.add(
        Audit(
            actor_id=job.owner_id,
            action="intake.processed",
            object_id=job.id,
            result=job.status,
        )
    )


def _failure(session: Session, claim: Claim, detail: str) -> str:
    locked = _fenced(session, claim)
    if locked is None:
        return "claim_lost"
    job, _ = locked
    if job.resolution_key is not None:
        item = session.get(IntakeItem, (job.id, job.resolution_key))
        if item is None:
            raise ValueError("补件目标不存在")
        record_outcome(
            session,
            job,
            Outcome(item.key, "needs_input", detail, item.data),
            item.source_ids,
            item,
        )
    elif job.retry_keys:
        for key in job.retry_keys:
            item = session.get(IntakeItem, (job.id, key))
            if item is not None:
                record_outcome(
                    session,
                    job,
                    Outcome(key, "failed", detail, item.data),
                    item.source_ids,
                    item,
                )
    else:
        record_outcome(
            session,
            job,
            Outcome("process", "failed", detail, {"stage": "process"}),
            claim.file_ids,
        )
    _complete(session, job, claim)
    return job.status


def _execute(
    factory: sessionmaker[Session],
    root: Path,
    claim: Claim,
    process: Processor,
    resolve: Resolver,
) -> str:
    if claim.attempt > MAX_ATTEMPTS:
        with factory.begin() as session:
            return _failure(session, claim, "任务多次中断，请核对原件并重试")
    parsed = _parse(factory, root, claim)
    if parsed is None:
        return "claim_lost"
    materials, failures = parsed
    with factory.begin() as session:
        locked = _fenced(session, claim)
        if locked is None:
            return "claim_lost"
        job, user = locked
        context = IntakeContext(
            session,
            user,
            root,
            "",
            purpose=job.purpose,
            retry_keys=tuple(job.retry_keys),
        )
        resolved = None
        if claim.resolving:
            _resolve(context, job, resolve, not failures)
        else:
            resolved = _process(context, job, process, materials, failures)
        _complete(session, job, claim, resolved)
        return job.status


def run_one(
    factory: sessionmaker[Session],
    root: Path | str,
    process: Processor,
    resolve: Resolver,
) -> bool:
    """Claim at most one batch. Processing and its receipts commit together."""
    with factory.begin() as session:
        claim = _claim(session)
    if claim is None:
        return False
    logger.info(
        "intake job_id=%s attempt=%s outcome=running", claim.job_id, claim.attempt
    )
    try:
        outcome = _execute(factory, Path(root), claim, process, resolve)
    except _LostLease:
        outcome = "lease_lost"
    except Exception as exc:
        detail = "材料处理失败，请稍后重试"
        if isinstance(exc, HTTPException) and exc.status_code in (409, 422):
            detail = exc.detail
        else:
            logger.exception(
                "intake job_id=%s attempt=%s error=%s",
                claim.job_id,
                claim.attempt,
                type(exc).__name__,
                exc_info=False,
            )
        with factory.begin() as session:
            outcome = _failure(session, claim, detail)
    logger.info(
        "intake job_id=%s attempt=%s outcome=%s", claim.job_id, claim.attempt, outcome
    )
    return True
