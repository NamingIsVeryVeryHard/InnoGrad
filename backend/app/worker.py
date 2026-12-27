"""Outbox/exports use short DB transactions; AI execution runs outside transactions."""

import argparse
import json
import logging
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from .access import can_read
from .assessments.rules import ASSESSMENT_KINDS
from .db import (
    AIJob,
    Archive,
    AssessmentReview,
    AttachmentAnalysis,
    ExportJob,
    File,
    Outbox,
    Submission,
    User,
    Version,
    WorkerHeartbeat,
    connect,
    now,
)
from .harness.contracts import (
    PlannerConfigError,
    PlannerInvalidOutputError,
    PlannerUnavailableError,
)
from .model_client.requests import (
    REVIEW_MODES,
    ReviewConfigError,
    review_runtime,
)
from .model_client.settings import RUNTIME_MODES
from .review_trace import ReviewTrace
from .submissions import annual, commands
from .submissions.review import CACHED_BLOCKS_KEY, Check, analyze


def process_exports(factory, limit=20):
    count = 0
    for _ in range(limit):
        with factory.begin() as session:
            row = session.scalar(
                select(ExportJob)
                .where(ExportJob.status == "queued")
                .order_by(ExportJob.created_at)
                .limit(1)
            )
            if not row:
                break
            claimed = session.execute(
                update(ExportJob)
                .where(ExportJob.id == row.id, ExportJob.status == "queued")
                .values(status="running")
            )
            if claimed.rowcount != 1:
                continue
            user = session.get(User, row.requested_by)
            records = []
            valid = row.expires_at > now()
            for item in row.manifest:
                sub = session.get(Submission, item["submission_id"])
                if not can_read(session, user, sub):
                    valid = False
                    break
                archive = session.get(Archive, item["archive_id"])
                version = session.get(Version, archive.version_id) if archive else None
                if not version or version.submission_id != sub.id:
                    valid = False
                    break
                files = []
                for fid in version.snapshot["file_ids"]:
                    file = session.get(File, fid)
                    files.append(
                        {
                            "file_id": file.id,
                            "name": file.name,
                            "sha256": file.sha256,
                            "size": file.size,
                        }
                    )
                record = {
                    "submission_id": sub.id,
                    "archive_id": archive.id,
                    "version_id": version.id,
                    "version_number": version.number,
                    "snapshot": version.snapshot,
                    "files": files,
                }
                if sub.kind in ASSESSMENT_KINDS:
                    review = session.scalar(
                        select(AssessmentReview).where(
                            AssessmentReview.version_id == version.id
                        )
                    )
                    if review and review.conclusion != "returned":
                        record["assessment"] = {
                            "conclusion": review.conclusion,
                            "note": review.note,
                            "result": {
                                key: value
                                for key, value in review.result.items()
                                if key != "original_suggestion"
                            },
                        }
                records.append(record)
            row.status = "succeeded" if valid else "cancelled"
            row.result = (
                {"schema_version": "1.0", "generated_at": now(), "records": records}
                if valid
                else None
            )
            row.error = None if valid else "权限已变化或任务过期，请重新申请"
            count += 1
    return count


def _fail_expired_jobs(session: Session) -> None:
    expired_ids = list(
        session.scalars(
            update(AIJob)
            .where(
                AIJob.status == "running",
                AIJob.lease_until < now(),
                AIJob.attempts >= annual.MAX_ATTEMPTS,
            )
            .values(
                status="failed",
                error="执行中断超过恢复上限",
                execution_token=None,
                lease_until=None,
                finished_at=now(),
            )
            .returning(AIJob.id)
        )
    )
    for expired_id in expired_ids:
        expired_job = session.get(AIJob, expired_id)
        if expired_job is not None:
            commands.apply_auto_decision(session, expired_job)
            trace = ReviewTrace(expired_job)
            trace.fields.update(code="lease_exhausted", retryable=False)
            trace.log("failed")


class _PackFile(BaseModel):
    id: str = Field(min_length=1)


class _PackFiles(BaseModel):
    files: list[_PackFile] = Field(default_factory=list)


def _load_reusable_blocks(
    session: Session, pack: Any
) -> dict[str, list[dict[str, object]]]:
    try:
        file_ids = [item.id for item in _PackFiles.model_validate(pack).files]
    except ValidationError:
        return {}
    if not file_ids:
        return {}
    rows = session.scalars(
        select(AttachmentAnalysis).where(
            AttachmentAnalysis.file_id.in_(file_ids),
            AttachmentAnalysis.status == "ready",
            AttachmentAnalysis.error.is_(None),
        )
    ).all()
    return {row.file_id: list(row.blocks) for row in rows if row.blocks}


def _review_error(exc: Exception, stage: str) -> tuple[str, str, bool]:
    cause = exc.__cause__ or exc
    if isinstance(exc, ReviewConfigError) or isinstance(cause, PlannerConfigError):
        return "configuration", "审核服务配置无效或与提交时不一致", False
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout", "等待模型服务响应超时", True
    if isinstance(cause, PlannerUnavailableError):
        return "service_unavailable", "审核服务暂时不可用", True
    if isinstance(cause, PlannerInvalidOutputError):
        return "rpc_invalid", "审核服务返回了无效的执行事件", False
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return (
            "http_status",
            f"模型服务拒绝请求（HTTP {status}）",
            status >= 500 or status == 429,
        )
    if isinstance(exc, httpx.TransportError):
        return "network", "无法连接模型服务或连接中断", True
    if (
        isinstance(cause, json.JSONDecodeError)
        or stage == "json"
        and isinstance(exc, ValueError)
    ):
        return "invalid_json", "模型返回内容无法解析为 JSON", False
    if (
        isinstance(exc, ValidationError)
        or stage == "schema"
        and isinstance(exc, ValueError)
    ):
        return "schema", "审核响应缺少必需字段或格式不符", False
    if stage == "evidence" and isinstance(exc, ValueError):
        return "evidence", "审核数据或原文证据未通过校验", False
    return "internal", "后台审核执行异常", False


_CONFIG_WAIT = timedelta(minutes=10)


def _waiting_for_runtime(session: Session, job: AIJob) -> bool:
    config = cast(dict[str, object], job.config)
    if config.get("mode") not in RUNTIME_MODES:
        return False
    try:
        review_runtime(config)
    except ReviewConfigError as exc:
        if job.status == "queued" and job.lease_until:
            return job.lease_until > now()
        deadline = (datetime.now(UTC) + _CONFIG_WAIT).isoformat()
        changed = session.scalar(
            update(AIJob)
            .where(
                AIJob.id == job.id,
                AIJob.status == job.status,
                AIJob.lease_until == job.lease_until,
                AIJob.execution_token == job.execution_token,
            )
            .values(status="queued", execution_token=None, lease_until=deadline)
            .returning(AIJob.id)
        )
        if changed:
            trace = ReviewTrace(job)
            trace.failure(exc, "configuration", False)
            trace.log("awaiting_compatible_worker")
        return True
    return False


def run_ai(factory, root=None, processor=None):
    """One attempt outside DB transaction. Expired leases recover, fenced writes reject late workers."""
    root = root or os.getenv("FILE_ROOT", "runtime/files")
    with factory.begin() as session:
        candidate = or_(
            AIJob.status == "queued",
            and_(AIJob.status == "running", AIJob.lease_until < now()),
        )
        candidates = cast(Session, session).scalars(
            select(AIJob)
            .where(candidate, AIJob.attempts < annual.MAX_ATTEMPTS)
            .order_by(AIJob.created_at)
            .execution_options(yield_per=1)
        )
        job = next(
            (
                row
                for row in candidates
                if processor is not None
                or not _waiting_for_runtime(cast(Session, session), row)
            ),
            None,
        )
        candidates.close()
        if not job:
            _fail_expired_jobs(cast(Session, session))
            return False
        pack = cast(dict[str, Any], job.input_pack)
        config = cast(dict[str, Any], job.config)
        is_assessment = (
            pack.get("snapshot", {}).get("requirements", {}).get("kind")
            in ASSESSMENT_KINDS
        )
        token = secrets.token_hex(24)
        result = session.execute(
            update(AIJob)
            .where(AIJob.id == job.id, candidate, AIJob.attempts < annual.MAX_ATTEMPTS)
            .values(
                status="running",
                execution_token=token,
                attempts=AIJob.attempts + 1,
                lease_until=(
                    datetime.now(UTC) + timedelta(minutes=15 if is_assessment else 10)
                ).isoformat(),
            )
        )
        if result.rowcount != 1:
            return False
        ident, attempts = job.id, job.attempts
        trace = ReviewTrace(job)
        sub = cast(Session, session).get(Submission, job.submission_id)
        is_annual = sub is not None and cast(
            bool, annual.enabled(sub, pack["snapshot"], job)
        )
        if sub and (
            is_annual or config.get("mode") in RUNTIME_MODES and not is_assessment
        ):
            pack = {**pack, "kind": sub.kind}
        parsed_blocks = (
            _load_reusable_blocks(cast(Session, session), pack)
            if processor is None and not is_annual and not is_assessment
            else None
        )
    started = time.monotonic()
    phases = []
    partial = {}

    def progress(stage, **details):
        if not is_assessment:
            return
        phases.append(
            {
                "stage": stage,
                "elapsed_seconds": round(time.monotonic() - started, 2),
                **details,
            }
        )
        partial.update(
            {k: v for k, v in details.items() if k in ("ocr_pages", "limitations")}
        )
        partial["progress"] = {
            "stage": stage,
            "updated_at": now(),
            "events": phases[-40:],
        }
        with factory.begin() as session:
            session.execute(
                update(AIJob)
                .where(
                    AIJob.id == ident,
                    AIJob.status == "running",
                    AIJob.execution_token == token,
                    AIJob.lease_until >= now(),
                )
                .values(result=dict(partial))
            )

    try:
        if config.get("mode") not in REVIEW_MODES:
            trace.enter("configuration")
            raise ReviewConfigError("审核模式无效，请重新发起审核")
        trace.enter("parsing")
        trace.log("running")
        with trace.active():
            progress("parsing")
            if processor is None:
                result = analyze(
                    {**pack, CACHED_BLOCKS_KEY: parsed_blocks}
                    if parsed_blocks
                    else pack,
                    config,
                    root,
                    progress=progress if is_assessment else None,
                )
            else:
                result = processor(pack, config, root)
        trace.enter("validate_report")
        # Validate processor result even if adapter implementations are replaced later.
        if result.get("automatic_approval") is not False:
            raise ValueError("Invalid approval field")
        for check in result["checks"]:
            Check.model_validate(check)
        if is_annual:
            annual.validate_report(result)
        assessment_error = result.get("assessment_error")
        stage = "scoring_failed" if assessment_error else "completed"
        progress(stage)
        if is_assessment:
            result["progress"] = partial["progress"]
        values: dict[str, Any] = {
            "status": "failed" if assessment_error else "succeeded",
            "result": result,
            "error": assessment_error,
        }
    except Exception as exc:
        code, reason, retryable = _review_error(exc, trace.current)
        trace.failure(exc, code, retryable)
        values = {
            "status": "queued"
            if is_annual
            and config.get("mode") not in RUNTIME_MODES
            and attempts < annual.MAX_ATTEMPTS
            else "failed",
            "result": {
                **partial,
                "progress": {"stage": "scoring_failed", "events": phases[-40:]},
            }
            if is_assessment
            else None,
            "error": reason,
        }
    outcome = "lease_lost"
    trace.enter("persist")
    try:
        with factory.begin() as session:
            completed = session.execute(
                update(AIJob)
                .where(
                    AIJob.id == ident,
                    AIJob.status == "running",
                    AIJob.execution_token == token,
                    AIJob.lease_until >= now(),
                )
                .values(
                    **values,
                    finished_at=None if values["status"] == "queued" else now(),
                    execution_token=None,
                    lease_until=None,
                )
            )
            if completed.rowcount == 1:
                completed_job = session.get(AIJob, ident)
                trace.enter("routing")
                commands.apply_auto_decision(session, completed_job)
                outcome = values["status"]
    except Exception as exc:
        trace.failure(exc, "transaction", True)
        trace.log("rolled_back")
        raise
    trace.log(outcome)
    # Job completion, automatic decision, and outbox are committed together.
    return True


def drain(factory, limit=100):
    count = 0
    for _ in range(limit):
        with factory.begin() as session:
            event = session.scalar(
                select(Outbox)
                .where(Outbox.status == "pending")
                .order_by(Outbox.created_at)
                .limit(1)
            )
            if not event:
                break
            claimed = session.execute(
                update(Outbox)
                .where(Outbox.id == event.id, Outbox.status == "pending")
                .values(status="processing")
            )
            if claimed.rowcount != 1:
                continue
            if event.kind == "review.approved":
                commands.archive_approved(session, event)
            elif event.kind != "submission.version_created":
                raise ValueError("Unknown event kind")
            # Submitted events acknowledge manual routing; no fictitious AI success.
            event.status = "done"
            count += 1
    return count


def run_intake(factory: sessionmaker[Session]) -> bool:
    from .intake.batches_worker import run_one
    from .intake.dispatch import process, resolve

    return run_one(factory, os.getenv("FILE_ROOT", "runtime/files"), process, resolve)


def _poll_intake(factory: sessionmaker[Session], once: bool) -> int:
    try:
        return int(run_intake(factory))
    except SQLAlchemyError as exc:
        logging.getLogger(__name__).error(
            "Intake database error: %s", type(exc).__name__
        )
        if once:
            raise SystemExit(1) from None
        return 0


def main() -> None:
    from threading import Thread

    from .model_client.settings import load_model_settings
    from .submissions.attachment_analysis import run_analysis

    load_model_settings()
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--intake-only", action="store_true")
    args = parser.parse_args()
    _, factory = connect()
    logging.getLogger("app.review_trace").setLevel(logging.INFO)
    logging.basicConfig(format="%(message)s")
    if args.intake_only:
        while True:
            count = _poll_intake(factory, args.once)
            if args.once:
                print(f"Processed {count} intake jobs")
                return
            if not count:
                time.sleep(1)

    def heartbeat() -> None:
        while True:
            try:
                with factory.begin() as session:
                    session.merge(WorkerHeartbeat(id="main", last_seen=now()))
            except SQLAlchemyError as exc:
                logging.getLogger(__name__).error(
                    "Worker heartbeat failed: %s", type(exc).__name__
                )
            if args.once:
                return
            time.sleep(5)

    if not args.once:
        Thread(target=heartbeat, name="worker-heartbeat", daemon=True).start()
    # Claim each model job only when its turn starts. Waiting in a local queue
    # would consume its lease while the previous Pi/DSH call was still running.
    while True:
        processed = 0
        for name, handler in [
            ("outbox", drain),
            ("exports", process_exports),
            ("ai", run_ai),
        ]:
            try:
                processed += int(handler(factory))
            except Exception as exc:
                logging.getLogger(__name__).exception(
                    "%s processing failed; durable job retained: %s",
                    name,
                    type(exc).__name__,
                    exc_info=False,
                )
                if args.once:
                    raise SystemExit(1) from None
        processed += _poll_intake(factory, args.once)
        try:
            processed += int(run_analysis(factory))
        except Exception as exc:
            logging.getLogger(__name__).exception(
                "Draft attachment analysis failed: %s",
                type(exc).__name__,
                exc_info=False,
            )
            if args.once:
                raise SystemExit(1) from None
        if args.once:
            heartbeat()
            print(f"Processed {processed} jobs/events")
            return
        if not processed:
            time.sleep(1)


if __name__ == "__main__":
    main()
