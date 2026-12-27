"""Submission, review, correction and archive tools."""

import asyncio
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast
from urllib.parse import quote

from fastapi import HTTPException, Request
from pydantic import Field, JsonValue
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import access, workbench
from ..access import error
from ..db import Archive, Assignment, File, Submission, Supervision, Task, User, Version
from ..submissions import api, commands
from ..submissions.forms import AttachmentRole, validate_submission_form
from .contracts import MANAGER, STAFF, STUDENT, Arguments, Context, Tool, tool
from .domain_common import (
    PARTICIPANTS,
    Identifier,
    LockVersion,
    Page,
    SubmissionId,
    body_without,
    page,
    submission_request,
)
from .requests import command_request

_GetSubmission = Callable[[Session, User, str, bool], Submission]
_get_submission = cast(_GetSubmission, access.get_sub)
_detail = cast(Callable[[str, User, Session], object], api.detail)
_listing = cast(Callable[[int, int, User, Session], Sequence[object]], api.listing)
_queue = cast(Callable[[User, Session], Sequence[object]], api.queue)
_create = cast(
    Callable[[api.CreateSubmission, Request, User, Session], object],
    api.create,
)
_save_draft = cast(
    Callable[[str, api.Draft, User, Session], object],
    api.draft,
)
_submit = cast(
    Callable[[Session, User, str, int, Path, dict[str, object] | None], object],
    commands.submit,
)
_relation = cast(Callable[[Session, str, str], Supervision | None], access.relation)
_reassign = cast(
    Callable[[str, api.Reassign, Request, User, Session], object],
    api.reassign,
)
_decide = cast(
    Callable[[Session, User, str, int, str, str, str], object],
    commands.decide,
)
_duplicates = cast(
    Callable[[str, User, Session], Sequence[object]], workbench.duplicates
)
_rerun_review = cast(Callable[[Session, User, str, str], object], commands.rerun_review)
_cancel_ai = cast(Callable[[str, Request, User, Session], object], api.cancel_ai)


class SaveDraft(SubmissionId):
    expected_lock_version: LockVersion
    form: dict[str, JsonValue] = Field(description="当前申报类型的完整工作稿表单。")
    file_ids: list[str] = Field(
        default_factory=list,
        max_length=30,
        description="省略沿用现有附件，空数组清空。",
    )
    file_roles: dict[str, AttachmentRole] = Field(
        default_factory=dict, description="省略沿用保留附件的现有用途。"
    )
    reference_ids: list[str] = Field(default_factory=list, max_length=100)


class SubmitForReview(api.SubmitVersion, SubmissionId):
    expected_lock_version: LockVersion


class ChangeReason(api.CorrectionInput, SubmissionId):
    expected_lock_version: LockVersion


class AssignReviewer(api.Reassign, SubmissionId):
    expected_lock_version: LockVersion


class RecordReviewDecision(api.Review, SubmissionId):
    expected_lock_version: LockVersion


class ResolveCorrection(api.CorrectionHandle):
    correction_id: Identifier
    expected_lock_version: LockVersion


class ArchiveInput(SubmissionId):
    archive_id: Identifier | None = Field(
        default=None, description="省略时读取当前有效归档，也可按旧归档 ID 回查历史。"
    )


class ReviewJobId(Arguments):
    job_id: Identifier


class StartReviewJob(api.RunInput, SubmissionId):
    pass


class DuplicateSearch(SubmissionId, Page):
    pass


class MaterialsInput(SubmissionId):
    file_ids: list[Identifier] | None = Field(default=None, min_length=1, max_length=30)
    version_id: Identifier | None = Field(
        default=None, description="省略时学生检查本人工作稿，教师检查当前提交版本。"
    )


class NotificationId(Arguments):
    notification_id: Identifier


class DOI(Arguments):
    doi: str = Field(min_length=1, max_length=300)


def get_submission(ctx: Context, args: SubmissionId) -> object:
    return _detail(args.submission_id, ctx.user, ctx.session)


def list_submissions(ctx: Context, args: Page) -> dict[str, object]:
    rows = _listing(args.offset, min(args.limit + 1, 100), ctx.user, ctx.session)
    more = len(rows) > args.limit
    if len(rows) == args.limit == 100:
        more = bool(_listing(args.offset + args.limit, 1, ctx.user, ctx.session))
    return {
        "items": list(rows[: args.limit]),
        "next_offset": args.offset + args.limit if more else None,
    }


def create_draft(ctx: Context, args: api.CreateSubmission) -> object:
    if args.reviewer_id and not args.task_id:
        reviewer = ctx.session.get(User, args.reviewer_id)
        if not reviewer or not reviewer.enabled:
            error(422, "请选择有效指导范围内的复核教师")
    request = command_request(ctx, "POST", "/api/v1/submissions")
    return _create(args, request, ctx.user, ctx.session)


def _submission_files(
    ctx: Context, sub: Submission, ids: Sequence[str]
) -> dict[str, File]:
    return {
        row.id: row
        for row in ctx.session.scalars(
            select(File).where(
                File.id.in_(ids),
                File.owner_id == sub.student_id,
                File.submission_id == sub.id,
            )
        )
    }


def save_draft(ctx: Context, args: SaveDraft) -> object:
    sub = _get_submission(ctx.session, ctx.user, args.submission_id, True)
    draft = cast(dict[str, object], sub.draft)
    payload = args.model_dump(exclude={"submission_id"}, exclude_unset=True)
    ids = (
        args.file_ids
        if "file_ids" in payload
        else cast(list[str], draft.get("file_ids", []))
    )
    if ids and len(_submission_files(ctx, sub, ids)) != len(set(ids)):
        error(422, "附件不可用或无权引用")
    payload["file_ids"] = ids
    if "file_roles" not in payload:
        roles = cast(dict[str, str], draft.get("file_roles") or {})
        payload["file_roles"] = {fid: roles[fid] for fid in ids if fid in roles}
    body = api.Draft.model_validate(payload)
    return _save_draft(sub.id, body, ctx.user, ctx.session)


def submit_for_review(ctx: Context, args: SubmitForReview) -> object:
    sub = _get_submission(ctx.session, ctx.user, args.submission_id, True)
    if sub.lock_version != args.expected_lock_version:
        error(409, "版本已变化，请刷新后重试")
    if sub.task_id and not ctx.session.scalar(
        select(Assignment.id).where(
            Assignment.task_id == sub.task_id, Assignment.student_id == sub.student_id
        )
    ):
        error(404, "没有该任务的提交资格")
    reviewer = ctx.session.get(User, sub.reviewer_id)
    if (
        not reviewer
        or not reviewer.enabled
        or reviewer.role != "teacher"
        or not _relation(ctx.session, reviewer.id, sub.student_id)
    ):
        error(422, "复核教师账号或指导授权已变化，请联系管理教师")
    supplement = args.supplement.model_dump() if args.supplement else None
    return _submit(
        ctx.session, ctx.user, sub.id, args.expected_lock_version, ctx.root, supplement
    )


def open_progress_update(ctx: Context, args: ChangeReason) -> object:
    return commands.open_progress_update(
        ctx.session,
        ctx.user,
        args.submission_id,
        args.expected_lock_version,
        args.reason,
    )


def list_reference_options(ctx: Context, args: SubmissionId) -> object:
    return api.reference_options(args.submission_id, ctx.user, ctx.session)


def find_duplicates(ctx: Context, args: DuplicateSearch) -> object:
    return page(_duplicates(args.submission_id, ctx.user, ctx.session), args)


def list_review_queue(ctx: Context, args: Page) -> object:
    return page(_queue(ctx.user, ctx.session), args)


def assign_reviewer(ctx: Context, args: AssignReviewer) -> object:
    body = body_without(api.Reassign, args, "submission_id")
    request = submission_request(ctx, args.submission_id, "reviewer")
    return _reassign(args.submission_id, body, request, ctx.user, ctx.session)


def record_review_decision(ctx: Context, args: RecordReviewDecision) -> object:
    return _decide(
        ctx.session,
        ctx.user,
        args.submission_id,
        args.expected_lock_version,
        args.version_id,
        args.outcome,
        args.opinion,
    )


def request_correction(ctx: Context, args: ChangeReason) -> object:
    return commands.request_correction(
        ctx.session,
        ctx.user,
        args.submission_id,
        args.expected_lock_version,
        args.reason,
    )


def resolve_correction(ctx: Context, args: ResolveCorrection) -> object:
    return commands.handle_correction(
        ctx.session,
        ctx.user,
        args.correction_id,
        args.expected_lock_version,
        args.outcome,
        args.opinion,
    )


def get_archive(ctx: Context, args: ArchiveInput) -> dict[str, object]:
    sub = _get_submission(ctx.session, ctx.user, args.submission_id, False)
    ident = args.archive_id or sub.effective_archive_id
    if ident is None:
        error(404, "没有有效归档")
    result = ctx.session.execute(
        select(Archive, Version)
        .join(Version, Version.id == Archive.version_id)
        .where(Archive.id == ident, Version.submission_id == sub.id)
    ).one_or_none()
    if result is None:
        error(404, "归档不存在或无权访问")
    archived, version = result
    return {
        "id": archived.id,
        "submission_id": sub.id,
        "version_id": version.id,
        "number": version.number,
        "snapshot": cast(dict[str, object], version.snapshot),
        "created_at": archived.created_at,
        "effective": archived.id == sub.effective_archive_id,
    }


def list_notifications(ctx: Context, args: Page) -> object:
    return page(api.review_notifications(ctx.user, ctx.session), args)


def mark_notification_read(ctx: Context, args: NotificationId) -> object:
    return api.read_review_notification(args.notification_id, ctx.user, ctx.session)


def _material_item(ctx: Context, row: File) -> dict[str, object]:
    path = (ctx.root / row.storage_key).resolve()
    available = (
        row.status == "ready"
        and path.is_relative_to(ctx.root.resolve())
        and path.is_file()
        and path.stat().st_size == row.size
    )
    item: dict[str, object] = {
        "file_id": row.id,
        "name": row.name,
        "available": available,
    }
    if row.owner_id == ctx.user.id:
        try:
            item["analysis"] = api.attachment_analysis(row.id, ctx.user, ctx.session)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            item["analysis"] = None
    return item


def check_materials(ctx: Context, args: MaterialsInput) -> dict[str, object]:
    sub = _get_submission(ctx.session, ctx.user, args.submission_id, False)
    version_id = args.version_id
    if sub.student_id != ctx.user.id:
        version_id = version_id or sub.current_version_id
    if version_id:
        version = ctx.session.get(Version, version_id)
        if not version or version.submission_id != sub.id:
            error(404, "提交版本不存在")
        source = cast(dict[str, object], version.snapshot)
        requirements = cast(dict[str, object], source.get("requirements", {}))
    else:
        source = cast(dict[str, object], sub.draft)
        task = ctx.session.get(Task, sub.task_id) if sub.task_id else None
        requirements = cast(dict[str, object], task.requirements) if task else None
    ids = args.file_ids or cast(list[str], source.get("file_ids", []))
    if version_id and not set(ids).issubset(
        cast(list[str], source.get("file_ids", []))
    ):
        error(404, "附件未进入指定提交版本")
    rows = _submission_files(ctx, sub, ids)
    if len(rows) != len(set(ids)):
        error(404, "材料附件不存在或不属于本次申报")
    items = [_material_item(ctx, rows[fid]) for fid in dict.fromkeys(ids)]
    form_error = None
    try:
        validate_submission_form(
            sub.kind, cast(dict[str, object], source.get("form", {})), ids, requirements
        )
    except (TypeError, ValueError) as exc:
        form_error = str(exc)
    return {
        "items": items,
        "form_error": form_error,
        "lock_version": sub.lock_version,
        "version_id": version_id,
    }


def start_review_job(ctx: Context, args: StartReviewJob) -> object:
    return _rerun_review(ctx.session, ctx.user, args.submission_id, args.version_id)


def get_review_job(ctx: Context, args: ReviewJobId) -> object:
    return api.ai_status(args.job_id, ctx.user, ctx.session)


def cancel_review_job(ctx: Context, args: ReviewJobId) -> object:
    request = command_request(
        ctx, "POST", f"/api/v1/ai-jobs/{quote(args.job_id, safe='')}/cancel"
    )
    return _cancel_ai(args.job_id, request, ctx.user, ctx.session)


def lookup_doi(ctx: Context, args: DOI) -> dict[str, str | None]:
    return asyncio.run(api.doi_lookup(args.doi, ctx.user))


TOOLS: tuple[Tool, ...] = (
    tool(
        "get_submission",
        "查看有权读取的申报、工作稿、历史版本及审核状态。",
        PARTICIPANTS,
        SubmissionId,
        get_submission,
    ),
    tool(
        "list_submissions",
        "分页查看当前有权读取的申报。",
        PARTICIPANTS,
        Page,
        list_submissions,
    ),
    tool(
        "create_draft",
        "创建本人申报工作稿。成果申报需有效复核教师，培养与考核申报需已分配任务。",
        STUDENT,
        api.CreateSubmission,
        create_draft,
        write=True,
    ),
    tool(
        "save_draft",
        "按当前版本保存本人完整工作稿。省略 reference_ids 时保留培养任务的旧引用。",
        STUDENT,
        SaveDraft,
        save_draft,
        write=True,
    ),
    tool(
        "submit_for_review",
        "确认后正式冻结本人工作稿并启动审核。expected_version 使用 get_submission 的 lock_version，回执中的 ai_job_id 用于 get_review_job。",
        STUDENT,
        SubmitForReview,
        submit_for_review,
        confirm=True,
    ),
    tool(
        "open_progress_update",
        "为本人已归档成果创建进展更新工作稿，旧归档继续生效。",
        STUDENT,
        ChangeReason,
        open_progress_update,
        confirm=True,
    ),
    tool(
        "list_reference_options",
        "列出本人培养和考核申报在任务期间可引用的已生效成果。",
        STUDENT,
        SubmissionId,
        list_reference_options,
    ),
    tool(
        "find_duplicates",
        "根据本人或授权可见申报查找同一学生、同类型的重复成果。",
        PARTICIPANTS,
        DuplicateSearch,
        find_duplicates,
    ),
    tool(
        "list_review_queue",
        "分页查看当前负责的待复核及审核异常事项。",
        STAFF,
        Page,
        list_review_queue,
    ),
    tool(
        "assign_reviewer",
        "将范围内待复核或待补正的申报交给有效指导教师。",
        MANAGER,
        AssignReviewer,
        assign_reviewer,
        confirm=True,
    ),
    tool(
        "record_review_decision",
        "确认对指定申报版本的通过或退回决定及意见。",
        STAFF,
        RecordReviewDecision,
        record_review_decision,
        confirm=True,
    ),
    tool(
        "request_correction",
        "对有效归档提出更正申请。",
        PARTICIPANTS,
        ChangeReason,
        request_correction,
        confirm=True,
    ),
    tool(
        "resolve_correction",
        "确认批准或拒绝范围内归档更正申请。",
        MANAGER,
        ResolveCorrection,
        resolve_correction,
        confirm=True,
    ),
    tool(
        "get_archive",
        "查看申报当前有效归档或明确指定的历史归档。",
        PARTICIPANTS,
        ArchiveInput,
        get_archive,
    ),
    tool(
        "check_materials",
        "按提交规则预检表单和附件可用性。本人可读取已有解析状态和候选证据，教师限已提交版本。",
        PARTICIPANTS,
        MaterialsInput,
        check_materials,
    ),
    tool(
        "start_review_job",
        "确认重新运行指定正式版本的材料审核。返回值 id 用作 get_review_job 或 cancel_review_job 的 job_id。",
        PARTICIPANTS,
        StartReviewJob,
        start_review_job,
        confirm=True,
    ),
    tool(
        "get_review_job",
        "读取有权查看的审核作业状态、审核结果及是否为历史作业。",
        PARTICIPANTS,
        ReviewJobId,
        get_review_job,
    ),
    tool(
        "cancel_review_job",
        "确认取消有权操作且仍在排队或运行的审核作业。",
        PARTICIPANTS,
        ReviewJobId,
        cancel_review_job,
        confirm=True,
    ),
    tool(
        "list_notifications",
        "分页读取本人的审核结果通知。",
        STUDENT,
        Page,
        list_notifications,
    ),
    tool(
        "mark_notification_read",
        "将本人的一条审核通知标为已读。",
        STUDENT,
        NotificationId,
        mark_notification_read,
        write=True,
    ),
    tool(
        "lookup_doi", "从 Crossref 查询论文 DOI 对应的标题。", STUDENT, DOI, lookup_doi
    ),
)
