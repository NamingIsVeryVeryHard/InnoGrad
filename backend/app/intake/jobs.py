"""MCP tools for authenticated file intake, progress and durable receipts."""

import hashlib
import json
from collections import Counter
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import Field, ValidationError
from sqlalchemy import select, update

from ..db import AttachmentAnalysis
from ..materials.parsing import AttachmentText
from ..mcp.contracts import STAFF, Arguments, Context, Tool, tool
from .batches import (
    INTAKE_ROLES,
    MAX_FILES,
    MAX_PORTFOLIO_FILES,
    MAX_UPLOAD_SIZE,
    IntakeFile,
    IntakeId,
    IntakeItem,
    IntakeJob,
    IntakeReceipt,
    IntakeUpload,
    ItemStatus,
    Purpose,
    authorized,
    covers_scope,
    current_scope,
    instant,
)
from .batches_worker import run_one
from .storage import (
    CSV,
    XLSX,
    ExpectedFile,
    file_for,
    file_metadata,
    issue_download,
    router,
    transfer_url,
    upload_for,
)

__all__ = ["TOOLS", "router", "run_one"]

ItemKey = Annotated[str, Field(min_length=1, max_length=300)]
JobStatus = Literal[
    "queued",
    "running",
    "needs_input",
    "done",
    "partial",
    "failed",
    "cancelled",
    "applied",
    "rolled_back",
]


class PrepareUpload(Arguments):
    files: list[ExpectedFile] = Field(
        default_factory=list, max_length=MAX_PORTFOLIO_FILES
    )


class UploadRef(Arguments):
    upload_id: IntakeId


class StartIntake(UploadRef):
    file_ids: list[IntakeId] | None = Field(
        default=None, min_length=1, max_length=MAX_PORTFOLIO_FILES
    )
    purpose: Purpose = "auto"


class Page(Arguments):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class ListJobs(Page):
    status: JobStatus | None = None


class JobRef(Page):
    job_id: IntakeId


class JobItems(JobRef):
    status: ItemStatus | None = None


class ResolveItem(Arguments):
    job_id: IntakeId
    key: ItemKey
    answer: dict[str, object] = Field(min_length=1)
    expected_version: int = Field(ge=1)


class JobWrite(Arguments):
    job_id: IntakeId
    expected_version: int | None = Field(default=None, ge=1)


class RetryItems(JobWrite):
    keys: list[ItemKey] | None = Field(default=None, min_length=1, max_length=200)


class ReceiptRef(Page):
    job_id: IntakeId | None = None
    receipt_id: IntakeId | None = None
    key: ItemKey | None = None


class FileRef(Arguments):
    file_id: IntakeId


class AnalysisRef(Page):
    file_id: IntakeId
    limit: int = Field(default=10, ge=1, le=50)
    text_offset: int = Field(default=0, ge=0)


class EvidenceRef(Page):
    file_id: IntakeId | None = None
    evidence_id: str | None = Field(default=None, min_length=1, max_length=60)
    page_number: int | None = Field(default=None, ge=1)
    paragraph_id: str | None = Field(default=None, min_length=1, max_length=255)
    limit: int = Field(default=10, ge=1, le=50)
    text_offset: int = Field(default=0, ge=0)


def _prepare(ctx: Context, args: PrepareUpload) -> dict[str, object]:
    if not authorized(ctx.user, ctx.user.id, ctx.user.role):
        raise HTTPException(403, "无材料收件权限")
    if ctx.user.role == "student" and len(args.files) > MAX_FILES:
        raise HTTPException(413, f"学生每批最多上传 {MAX_FILES} 份材料")
    if sum(item.size or 0 for item in args.files) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, "本次收件合计不能超过 200 MiB")
    if len({item.name for item in args.files}) != len(args.files):
        raise HTTPException(422, "清单中存在重名文件，请分别命名")
    upload = IntakeUpload(
        id=str(uuid4()),
        owner_id=ctx.user.id,
        owner_role=ctx.user.role,
        scope_ids=sorted(current_scope(ctx.session, ctx.user)),
        manifest=[item.model_dump(mode="json") for item in args.files],
    )
    ctx.session.add(upload)
    ctx.session.flush()
    return {
        "upload_id": upload.id,
        "upload_url": transfer_url(ctx, f"/api/v1/intake/{upload.id}/upload"),
        "file_upload_url": transfer_url(ctx, f"/api/v1/intake/{upload.id}/files"),
        "next_action": "get_upload",
    }


def _upload(ctx: Context, args: UploadRef) -> dict[str, object]:
    upload = upload_for(ctx.session, ctx.user, args.upload_id)
    files = ctx.session.scalars(
        select(IntakeFile)
        .where(IntakeFile.upload_id == upload.id)
        .order_by(IntakeFile.created_at, IntakeFile.id)
    ).all()
    received = {row.name for row in files}
    return {
        "upload_id": upload.id,
        "files": [file_metadata(row) for row in files],
        "missing": [
            item["name"] for item in upload.manifest if item["name"] not in received
        ],
        "next_action": "start_intake" if files else "upload",
    }


def _start(ctx: Context, args: StartIntake) -> dict[str, object]:
    if args.purpose == "student_records" and ctx.user.role != "manager":
        raise HTTPException(403, "仅管理老师可批量建档")
    if args.purpose == "paper" and ctx.user.role != "student":
        raise HTTPException(403, "仅学生本人可创建论文草稿")
    if args.purpose == "portfolio" and ctx.user.role not in STAFF:
        raise HTTPException(403, "仅教师可批量登记学生材料")
    if args.file_ids is None and args.purpose != "portfolio":
        raise HTTPException(422, "请指定本次投递的 file_ids")
    if args.file_ids and len(set(args.file_ids)) != len(args.file_ids):
        raise HTTPException(422, "请去除重复的 file_id")
    # Serialize selection creation with concurrent uploads and duplicate starts.
    ctx.session.execute(
        update(IntakeUpload)
        .where(IntakeUpload.id == args.upload_id, IntakeUpload.owner_id == ctx.user.id)
        .values(updated_at=instant())
    )
    upload = upload_for(ctx.session, ctx.user, args.upload_id)
    files = select(IntakeFile.id, IntakeFile.media_type).where(
        IntakeFile.upload_id == upload.id
    )
    if args.file_ids:
        files = files.where(IntakeFile.id.in_(args.file_ids))
    found = ctx.session.execute(
        files.order_by(IntakeFile.created_at, IntakeFile.id)
    ).all()
    if args.file_ids and len(found) != len(args.file_ids):
        raise HTTPException(404, "原件不存在或不属于本次收件")
    if not found:
        raise HTTPException(422, "请先上传材料")
    file_ids = args.file_ids or [row.id for row in found]
    purpose = args.purpose
    if (
        purpose == "auto"
        and ctx.user.role in STAFF
        and (
            ctx.user.role == "teacher"
            or len(file_ids) > MAX_FILES
            or any(row.media_type not in (CSV, XLSX) for row in found)
        )
    ):
        purpose = "portfolio"
    if purpose != "portfolio" and len(file_ids) > MAX_FILES:
        raise HTTPException(413, f"该类任务每批最多 {MAX_FILES} 份材料")
    selection = json.dumps([purpose, sorted(file_ids)]).encode()
    digest = hashlib.sha256(selection).hexdigest()
    job = ctx.session.scalar(
        select(IntakeJob).where(
            IntakeJob.upload_id == upload.id,
            IntakeJob.selection_digest == digest,
        )
    )
    if job is not None:
        return summary(visible_job(ctx, job.id))
    job = IntakeJob(
        id=str(uuid4()),
        upload_id=upload.id,
        owner_id=ctx.user.id,
        owner_role=ctx.user.role,
        scope_ids=sorted(current_scope(ctx.session, ctx.user)),
        purpose=purpose,
        file_ids=file_ids,
        selection_digest=digest,
    )
    ctx.session.add(job)
    ctx.session.flush()
    return summary(job)


def visible_job(ctx: Context, job_id: str) -> IntakeJob:
    job = ctx.session.get(IntakeJob, job_id, populate_existing=True)
    if (
        job is None
        or not authorized(ctx.user, job.owner_id, job.owner_role)
        or not covers_scope(
            ctx.session,
            ctx.user.id,
            current_scope(ctx.session, ctx.user),
            job.scope_ids,
        )
    ):
        raise HTTPException(404, "任务不存在或无权访问")
    return job


def summary(job: IntakeJob) -> dict[str, object]:
    next_action = {
        "queued": "get_job",
        "running": "get_job",
        "needs_input": "start_intake" if job.purpose == "preview" else "resolve_item",
        "partial": "retry_items",
        "failed": "retry_items",
        "done": "get_receipt",
    }.get(job.status)
    if job.purpose == "portfolio" and job.status in ("done", "needs_input", "partial"):
        next_action = "preview_import"
    return {
        "job_id": job.id,
        "upload_id": job.upload_id,
        "status": job.status,
        "purpose": job.purpose,
        "version": job.version,
        "file_count": len(job.file_ids),
        "processed_files": job.processed_files,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "next_action": next_action,
    }


def list_jobs(
    ctx: Context, args: ListJobs, *, purpose: Purpose | None = None
) -> dict[str, object]:
    if not authorized(ctx.user, ctx.user.id, ctx.user.role):
        raise HTTPException(403, "无材料收件权限")
    scope = current_scope(ctx.session, ctx.user)
    query = select(IntakeJob).where(
        IntakeJob.owner_id == ctx.user.id, IntakeJob.owner_role == ctx.user.role
    )
    if purpose:
        query = query.where(IntakeJob.purpose == purpose)
    if args.status is not None:
        query = query.where(IntakeJob.status == args.status)
    rows = ctx.session.scalars(
        query.order_by(
            IntakeJob.created_at.desc(), IntakeJob.id.desc()
        ).execution_options(yield_per=100)
    )
    results: list[dict[str, object]] = []
    skipped = 0
    try:
        for row in rows:
            if not covers_scope(ctx.session, ctx.user.id, scope, row.scope_ids):
                continue
            if skipped < args.offset:
                skipped += 1
                continue
            results.append(summary(row))
            if len(results) > args.limit:
                break
    finally:
        rows.close()
    return {
        "items": results[: args.limit],
        "next_offset": args.offset + args.limit if len(results) > args.limit else None,
    }


def _item(row: IntakeItem | IntakeReceipt) -> dict[str, object]:
    result: dict[str, object] = {
        "key": row.key,
        "status": row.status,
        "summary": row.summary,
        "data": row.data,
        "file_ids": row.source_ids,
    }
    if isinstance(row, IntakeItem):
        result.update(
            receipt_id=row.receipt_id, attempts=row.attempts, updated_at=row.updated_at
        )
    else:
        result.update(
            receipt_id=row.id,
            version=row.version,
            answer=row.answer,
            created_at=row.created_at,
        )
    return result


def _job(ctx: Context, args: JobRef) -> dict[str, object]:
    job = visible_job(ctx, args.job_id)
    query = select(IntakeItem).where(IntakeItem.job_id == job.id)
    if isinstance(args, JobItems) and args.status is not None:
        query = query.where(IntakeItem.status == args.status)
    rows = ctx.session.scalars(
        query.order_by(IntakeItem.created_at, IntakeItem.key)
        .offset(args.offset)
        .limit(args.limit + 1)
    ).all()
    counts = Counter(
        ctx.session.scalars(
            select(IntakeItem.status).where(IntakeItem.job_id == job.id)
        )
    )
    return {
        **summary(job),
        "file_ids": job.file_ids,
        "counts": dict(counts),
        "items": [_item(row) for row in rows[: args.limit]],
        "next_offset": args.offset + args.limit if len(rows) > args.limit else None,
    }


def write_job(ctx: Context, job_id: str, expected: int | None) -> IntakeJob:
    job = visible_job(ctx, job_id)
    if expected is not None and expected != job.version:
        raise HTTPException(409, f"任务已更新，请用 get_job 读取版本 {job.version}")
    changed = ctx.session.scalar(
        update(IntakeJob)
        .where(
            IntakeJob.id == job.id,
            IntakeJob.owner_id == ctx.user.id,
            IntakeJob.version == job.version,
        )
        .values(version=IntakeJob.version + 1, updated_at=instant())
        .returning(IntakeJob.id)
    )
    if changed is None:
        raise HTTPException(409, "任务已更新，请用 get_job 重新读取")
    return job


def _enqueue(job: IntakeJob) -> dict[str, object]:
    job.status = "queued"
    job.attempts = 0
    job.processed_files = 0
    return summary(job)


def _resolve_item(ctx: Context, args: ResolveItem) -> dict[str, object]:
    job = write_job(ctx, args.job_id, args.expected_version)
    if job.purpose == "portfolio":
        raise HTTPException(409, "请用 resolve_conflicts 核对学生及材料归属")
    if job.status != "needs_input" or job.purpose == "preview":
        raise HTTPException(409, "当前任务无法补件")
    item = ctx.session.get(IntakeItem, (job.id, args.key))
    if item is None or item.status != "needs_input":
        raise HTTPException(409, "请指定待补充的处理项")
    job.resolution_key = args.key
    job.resolution_answer = args.answer
    return _enqueue(job)


def _retry(ctx: Context, args: RetryItems) -> dict[str, object]:
    job = write_job(ctx, args.job_id, args.expected_version)
    if job.status not in ("partial", "failed", "needs_input"):
        raise HTTPException(409, "当前任务无法重试")
    failed = set(
        ctx.session.scalars(
            select(IntakeItem.key).where(
                IntakeItem.job_id == job.id, IntakeItem.status == "failed"
            )
        )
    )
    selected = set(args.keys) if args.keys else failed
    if not selected or not selected.issubset(failed):
        raise HTTPException(409, "仅可重试失败的处理项")
    job.retry_keys = sorted(selected)
    return _enqueue(job)


def _cancel(ctx: Context, args: JobWrite) -> dict[str, object]:
    job = write_job(ctx, args.job_id, args.expected_version)
    if job.purpose == "portfolio" and ctx.session.scalar(
        select(IntakeItem.key)
        .where(
            IntakeItem.job_id == job.id,
            IntakeItem.data["action"].as_string() == "applied",
        )
        .limit(1)
    ):
        raise HTTPException(409, "已有材料登记，请先用 rollback_import 撤销")
    if job.status not in ("queued", "running", "needs_input"):
        raise HTTPException(409, "任务已结束")
    job.status = "cancelled"
    job.lease_until = None
    job.execution_token = None
    job.resolution_answer = None
    job.resolution_key = None
    job.retry_keys = []
    return summary(job)


def _receipt(ctx: Context, args: ReceiptRef) -> dict[str, object]:
    if args.receipt_id:
        row = ctx.session.get(IntakeReceipt, args.receipt_id)
        if (
            row is None
            or args.job_id not in (None, row.job_id)
            or args.key not in (None, row.key)
        ):
            raise HTTPException(404, "回执不存在或无权访问")
        job = visible_job(ctx, row.job_id)
        return {"job_id": job.id, "actor_id": job.owner_id, **_item(row)}
    if not args.job_id:
        raise HTTPException(422, "请提供 job_id 或 receipt_id")
    job = visible_job(ctx, args.job_id)
    query = select(IntakeReceipt).where(IntakeReceipt.job_id == job.id)
    if args.key:
        query = query.where(IntakeReceipt.key == args.key)
    rows = ctx.session.scalars(
        query.order_by(IntakeReceipt.version.desc(), IntakeReceipt.key)
        .offset(args.offset)
        .limit(args.limit + 1)
    ).all()
    return {
        **summary(job),
        "actor_id": job.owner_id,
        "items": [_item(row) for row in rows[: args.limit]],
        "next_offset": args.offset + args.limit if len(rows) > args.limit else None,
    }


def _analysis(ctx: Context, args: AnalysisRef | EvidenceRef) -> dict[str, object]:
    file_id = args.file_id
    index = None
    if isinstance(args, EvidenceRef) and args.evidence_id:
        ref, _, position = args.evidence_id.rpartition(":")
        if file_id not in (None, ref) or not position.isdecimal() or int(position) < 1:
            raise HTTPException(422, "证据引用无效")
        file_id, index = ref, int(position)
    if not file_id:
        raise HTTPException(422, "请提供 file_id 或 evidence_id")
    row = file_for(ctx.session, ctx.user, file_id)
    if isinstance(row, IntakeFile):
        error, stored = row.analysis_error, row.blocks
        status = "failed" if error else "ready" if stored else "pending"
    else:
        analysis = ctx.session.get(AttachmentAnalysis, file_id)
        error = "附件解析失败" if analysis and analysis.error else None
        stored = analysis.blocks if analysis and analysis.status == "ready" else None
        status = analysis.status if analysis else "pending"
    matches: list[dict[str, object]] = []
    count = 0
    end = args.offset + args.limit
    for i, raw in enumerate(stored or [], 1):
        if index is not None and index != i:
            continue
        try:
            block = AttachmentText.model_validate(raw)
        except ValidationError:
            continue
        if block.file_id not in (None, file_id) or block.sha256 not in (
            None,
            row.sha256,
        ):
            continue
        if isinstance(args, EvidenceRef) and (
            args.page_number not in (None, block.page_number)
            or args.paragraph_id not in (None, block.paragraph_id)
        ):
            continue
        count += 1
        if count <= args.offset or count > end:
            continue
        matches.append(
            {
                "evidence_id": f"{row.id}:{i}",
                "file_id": row.id,
                "page_number": block.page_number,
                "paragraph_id": block.paragraph_id,
                "parser": block.parser,
                "ocr_confidence": block.ocr_confidence,
                "text": block.text[args.text_offset : args.text_offset + 4000],
                "text_length": len(block.text),
            }
        )
    if index is not None and not count:
        raise HTTPException(404, "证据不存在或无权访问")
    return {
        **file_metadata(row),
        "status": status,
        "error": error,
        "blocks": matches,
        "total": count,
        "next_offset": end if end < count else None,
    }


def _download(ctx: Context, args: FileRef) -> dict[str, object]:
    return issue_download(ctx, args.file_id)


TOOLS: tuple[Tool, ...] = (
    tool(
        "prepare_upload",
        "创建个人收件。本人登录 upload_url 上传，或由宿主用有 write 权限的 Bearer 令牌向 file_upload_url 发送 multipart file。",
        INTAKE_ROLES,
        PrepareUpload,
        _prepare,
        write=True,
    ),
    tool(
        "get_upload",
        "列出本人已上传的文件及 file_id，核对缺失清单。",
        INTAKE_ROLES,
        UploadRef,
        _upload,
    ),
    tool(
        "start_intake",
        "教师批量登记论文、简历、报告、成绩等用 purpose=portfolio，可省略 file_ids 选择全部已上传文件，完成后用 preview_import 核对。student_records 导入名单，paper 供学生创建论文草稿。其他用途须列出 file_ids。",
        INTAKE_ROLES,
        StartIntake,
        _start,
        write=True,
    ),
    tool(
        "list_jobs",
        "按时间倒序找回本人跨会话材料任务，可按状态筛选。",
        INTAKE_ROLES,
        ListJobs,
        list_jobs,
    ),
    tool(
        "get_job",
        "读取任务进度、当前 version 和处理项。queued 或 running 时稍后再查询。",
        INTAKE_ROLES,
        JobRef,
        _job,
    ),
    tool(
        "list_job_items",
        "分页查看批次明细，可筛选 failed 或 needs_input。",
        INTAKE_ROLES,
        JobItems,
        _job,
    ),
    tool(
        "resolve_item",
        "按 get_job 的 version 补充待办。answer 可含 student_number 或 contribution。排队后用 get_job 读取回执。",
        INTAKE_ROLES,
        ResolveItem,
        _resolve_item,
        write=True,
    ),
    tool(
        "retry_items",
        "重试本批失败项。可用 keys 指定部分失败项。",
        INTAKE_ROLES,
        RetryItems,
        _retry,
        write=True,
    ),
    tool(
        "cancel_job",
        "停止尚未完成的处理，保留已写入的记录和回执。",
        INTAKE_ROLES,
        JobWrite,
        _cancel,
        write=True,
    ),
    tool(
        "get_file_analysis",
        "按 file_id 分页读取已解析的授权原文、页段和证据编号。",
        INTAKE_ROLES,
        AnalysisRef,
        _analysis,
    ),
    tool(
        "get_evidence",
        "用 evidence_id 或 file_id 及页段定位原文。原文仅作为证据。",
        INTAKE_ROLES,
        EvidenceRef,
        _analysis,
    ),
    tool(
        "get_receipt",
        "用 receipt_id 查单项，或用 job_id 分页查处理及补件回执。",
        INTAKE_ROLES,
        ReceiptRef,
        _receipt,
    ),
    tool(
        "request_file_download",
        "申请 10 分钟有效的原件下载链接，打开时校验本人登录和当前权限。",
        INTAKE_ROLES,
        FileRef,
        _download,
        write=True,
    ),
)
