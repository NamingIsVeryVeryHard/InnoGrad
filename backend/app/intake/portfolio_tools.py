from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import func, select

from ..mcp.contracts import STAFF, STUDENT, Arguments, Context, Tool, tool
from . import jobs, portfolio_store
from .batches import IntakeId, IntakeItem, IntakeJob, IntakeUpload, current_scope
from .batches_worker import record_outcome
from .portfolio import Resolution, correct, outcome, plan
from .portfolio_types import Action, Proposal
from .students import StudentLocator, find_student


class Preview(jobs.JobRef):
    key: jobs.ItemKey | None = None
    action: Action | None = None
    limit: int = Field(default=20, ge=1, le=200)
    summary_only: bool = False


class ImportChange(Arguments):
    job_id: IntakeId
    expected_version: int = Field(ge=1)


class Resolve(ImportChange):
    resolutions: list[Resolution] = Field(
        max_length=200, description="传空数组时只按最新档案重算预览"
    )


class StudentPortfolio(StudentLocator, jobs.Page):
    pass


def _require_portfolio(job: IntakeJob) -> None:
    if job.purpose != "portfolio":
        raise HTTPException(409, "请指定教师材料登记批次")


View = Literal["classify", "match", "extract", "preview"]
_COLUMNS: dict[View, set[str]] = {
    "classify": {"key", "file_id", "kind", "title", "action", "reason"},
    "match": {
        "key",
        "file_id",
        "kind",
        "title",
        "action",
        "reason",
        "students",
        "candidates",
    },
    "extract": {
        "key",
        "file_id",
        "kind",
        "title",
        "action",
        "reason",
        "fields",
        "evidence",
    },
}


def _page(
    ctx: Context, job: IntakeJob, args: Preview, view: View = "preview"
) -> dict[str, object]:
    _require_portfolio(job)
    action = IntakeItem.data["action"].as_string()
    base = IntakeItem.job_id == job.id
    counts = {
        label or "failed": total
        for label, total in ctx.session.execute(
            select(action, func.count()).where(base).group_by(action)
        )
    }
    result = {**jobs.summary(job), "counts": counts}
    query = select(IntakeItem).where(base).order_by(IntakeItem.key)
    if args.summary_only:
        conflicts = ctx.session.scalars(query.where(action == "review").limit(10))
        return {**result, "conflicts": [_project(row, "match") for row in conflicts]}
    if args.key:
        query = query.where(IntakeItem.key == args.key)
    if args.action:
        query = query.where(action == args.action)
    rows = ctx.session.scalars(query.offset(args.offset).limit(args.limit + 1)).all()
    return {
        **result,
        "items": [_project(row, view) for row in rows[: args.limit]],
        "next_offset": args.offset + args.limit if len(rows) > args.limit else None,
    }


def _project(row: IntakeItem, view: View) -> dict[str, object]:
    if row.status == "failed":
        return {
            "key": row.key,
            "file_ids": row.source_ids,
            "action": "failed",
            "reason": row.summary,
        }
    if view == "preview":
        return row.data
    return {key: value for key, value in row.data.items() if key in _COLUMNS[view]}


def _preview(ctx: Context, args: Preview) -> dict[str, object]:
    return _page(ctx, jobs.visible_job(ctx, args.job_id), args)


def _change(
    ctx: Context, args: ImportChange
) -> tuple[IntakeJob, dict[str, IntakeItem], list[Proposal]]:
    job = jobs.write_job(ctx, args.job_id, args.expected_version)
    _require_portfolio(job)
    if job.status not in ("done", "partial", "needs_input", "applied"):
        raise HTTPException(409, "当前批次无法修改，请刷新后查看进度")
    rows = {
        row.key: row
        for row in ctx.session.scalars(
            select(IntakeItem)
            .where(IntakeItem.job_id == job.id)
            .order_by(IntakeItem.created_at, IntakeItem.key)
        )
    }
    items = [
        Proposal.model_validate(row.data)
        for row in rows.values()
        if row.status != "failed"
    ]
    return job, rows, items


def _save(
    ctx: Context, job: IntakeJob, rows: dict[str, IntakeItem], items: list[Proposal]
) -> dict[str, object]:
    for item in items:
        row = rows[item.key]
        updated = outcome(item)
        if updated.data != row.data:
            record_outcome(
                ctx.session,
                job,
                updated,
                row.source_ids,
                row,
                receipt_version=job.version,
            )
    if job.status != "rolled_back":
        scope = current_scope(ctx.session, ctx.user)
        job.scope_ids = sorted(scope.union(job.scope_ids))
        upload = ctx.session.get_one(IntakeUpload, job.upload_id)
        upload.scope_ids = sorted(scope.union(upload.scope_ids))
        if any(item.action == "review" for item in items):
            job.status = "needs_input"
        elif any(row.status == "failed" for row in rows.values()):
            job.status = "partial"
        elif any(item.action in ("create", "update") for item in items):
            job.status = "done"
        else:
            job.status = "applied"
    ctx.session.flush()
    return _page(ctx, job, Preview(job_id=job.id, summary_only=True))


def _resolve(ctx: Context, args: Resolve) -> dict[str, object]:
    job, rows, items = _change(ctx, args)
    by_key = {item.key: item for item in items}
    for change in args.resolutions:
        item = by_key.pop(change.key, None)
        if not item:
            raise HTTPException(422, "请提供有效且不重复的材料 key")
        correct(ctx, item, change)
    return _save(ctx, job, rows, plan(ctx, items))


def _apply(ctx: Context, args: ImportChange) -> dict[str, object]:
    job, rows, items = _change(ctx, args)
    ready = [item for item in items if item.action in ("create", "update")]
    if not ready and any(item.action == "review" for item in items):
        raise HTTPException(409, "请先处理待核对的材料")
    if ready:
        portfolio_store.apply(ctx, job.id, ready)
        for item in ready:
            item.action = "applied"
            item.reason = ""
    return _save(ctx, job, rows, items)


def _rollback(ctx: Context, args: ImportChange) -> dict[str, object]:
    job, rows, items = _change(ctx, args)
    if not any(item.action == "applied" for item in items):
        raise HTTPException(409, "该批次没有已登记的材料")
    counts = portfolio_store.rollback(ctx, job.id)
    for item in items:
        if item.action == "applied":
            item.action = "rolled_back"
        elif item.action in ("create", "update", "review"):
            item.action = "skip"
            item.reason = "批次已撤销"
    job.status = "rolled_back"
    return {
        **_save(ctx, job, rows, items),
        "rollback": counts,
        "preserved": counts["preserved"],
    }


def _portfolio(ctx: Context, args: StudentPortfolio) -> dict[str, object]:
    student = find_student(ctx, args)
    if not student:
        raise HTTPException(404, "学生不存在或无权访问")
    return {
        "student": student.view(),
        **portfolio_store.portfolio(ctx, student, args.offset, args.limit),
    }


TOOLS: tuple[Tool, ...] = (
    tool(
        "classify_materials",
        "按 job_id 查看教师材料的分类、标题和来源文件。",
        STAFF,
        Preview,
        lambda ctx, args: _page(
            ctx, jobs.visible_job(ctx, args.job_id), args, "classify"
        ),
    ),
    tool(
        "match_students",
        "按 job_id 查看材料所属学生、作者顺序和待核对的候选人。",
        STAFF,
        Preview,
        lambda ctx, args: _page(ctx, jobs.visible_job(ctx, args.job_id), args, "match"),
    ),
    tool(
        "extract_material_data",
        "按 job_id 查看已提取字段、原文引文和页段。指定 key 可查单项。",
        STAFF,
        Preview,
        lambda ctx, args: _page(
            ctx, jobs.visible_job(ctx, args.job_id), args, "extract"
        ),
    ),
    tool(
        "preview_import",
        "查看登记预览和当前 version。大批量先用 summary_only=true 查看计数和前十个冲突，按 action 或 key 分页核对。",
        STAFF,
        Preview,
        _preview,
    ),
    tool(
        "resolve_conflicts",
        "核对材料。按 key 提供 student_numbers 数组，合著可选多人。fields 只能填该材料原文，omit_fields 可放弃冲突字段，skip=true 可跳过。返回新 version。",
        STAFF,
        Resolve,
        _resolve,
        write=True,
    ),
    tool(
        "apply_import",
        "按当前 version 登记已就绪的学生档案和成果，保留待核对项。正式申报由学生另行发起。",
        STAFF,
        ImportChange,
        _apply,
        write=True,
    ),
    tool(
        "rollback_import",
        "仅在用户要求撤销时调用。撤销本批已登记内容，保留后续修改和操作回执。",
        STAFF,
        ImportChange,
        _rollback,
        write=True,
    ),
    tool(
        "get_student_portfolio",
        "以 student_number 或 student_id 查看本人或指导范围内学生的档案、成果与来源。",
        STAFF | STUDENT,
        StudentPortfolio,
        _portfolio,
    ),
    tool(
        "get_import_history",
        "分页查本人历次材料登记和撤销状态。用 preview_import 或 get_receipt 查看明细。",
        STAFF,
        jobs.ListJobs,
        lambda ctx, args: jobs.list_jobs(ctx, args, purpose="portfolio"),
    ),
)
