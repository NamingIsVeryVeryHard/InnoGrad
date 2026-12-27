"""Scoped downloads, operational status and audit queries."""

from collections.abc import Callable
from typing import cast
from urllib.parse import quote

from fastapi import Request
from sqlalchemy.orm import Session

from ..access import error
from ..assessments import api as assessments
from ..db import ExportJob, User
from ..submissions import api
from .contracts import ALL, Arguments, Context, Empty, Tool, tool
from .domain_common import (
    OPERATOR,
    PARTICIPANTS,
    Identifier,
    ListEndpoint,
    Page,
    TaskId,
    page,
)
from .requests import command_request

_export = cast(Callable[[api.ExportInput, Request, User, Session], object], api.export)
_status = cast(Callable[[str, User, Session], object], api.export_status)
_owned = cast(Callable[[str, User, Session], ExportJob], api.export_owned)
_operations = cast(ListEndpoint, api.annual_operations)
_retry = cast(
    Callable[[str, Request, User, Session], object], api.annual_operations_retry
)
_capabilities = cast(Callable[[User], object], api.ai_capabilities)
_event = cast(Callable[[str, User, Session], object], api.event_status)


class ExportId(Arguments):
    export_id: Identifier


class EventId(Arguments):
    event_id: Identifier


class OperationId(Arguments):
    job_id: Identifier


def create_export(ctx: Context, args: api.ExportInput) -> object:
    request = command_request(ctx, "POST", "/api/v1/exports")
    return _export(args, request, ctx.user, ctx.session)


def get_export(ctx: Context, args: ExportId) -> object:
    return _status(args.export_id, ctx.user, ctx.session)


def request_export_download(ctx: Context, args: ExportId) -> dict[str, object]:
    row = _owned(args.export_id, ctx.user, ctx.session)
    if row.status != "succeeded":
        error(409, "导出尚未就绪或已被取消")
    path = f"/api/v1/exports/{quote(row.id, safe='')}/download"
    return {
        "export_id": row.id,
        "download_url": ctx.base_url.rstrip("/") + path,
        "expires_at": row.expires_at,
    }


def request_assessment_export(ctx: Context, args: TaskId) -> dict[str, str]:
    assessments.task_rows(args.task_id, ctx.user, ctx.session, include_triage=False)
    path = f"/api/v1/assessment-tasks/{quote(args.task_id, safe='')}/export"
    return {"task_id": args.task_id, "download_url": ctx.base_url.rstrip("/") + path}


def list_audit_logs(ctx: Context, args: Page) -> object:
    # The application imports the tool registry at startup.
    from .. import main

    logs = cast(ListEndpoint, main.audit_logs)
    return page(logs(ctx.user, ctx.session), args)


def get_workspace_status(ctx: Context, _: Empty) -> object:
    from .. import main

    status = cast(Callable[[User, Session], object], main.status)
    return status(ctx.user, ctx.session)


def list_review_operations(ctx: Context, args: Page) -> object:
    return page(_operations(ctx.user, ctx.session), args)


def retry_review_operation(ctx: Context, args: OperationId) -> object:
    path = f"/api/v1/annual-review/operations/{quote(args.job_id, safe='')}/retry"
    return _retry(
        args.job_id, command_request(ctx, "POST", path), ctx.user, ctx.session
    )


def get_ai_capabilities(ctx: Context, _: Empty) -> object:
    return _capabilities(ctx.user)


def get_event(ctx: Context, args: EventId) -> object:
    return _event(args.event_id, ctx.user, ctx.session)


TOOLS: tuple[Tool, ...] = (
    tool(
        "create_export",
        "确认创建有效归档导出任务，按申报 ID 冻结归档清单。",
        PARTICIPANTS,
        api.ExportInput,
        create_export,
        confirm=True,
    ),
    tool(
        "get_export",
        "查询本人导出任务的状态和到期时间，重新核对归档范围。",
        PARTICIPANTS,
        ExportId,
        get_export,
    ),
    tool(
        "request_export_download",
        "取得本人已完成归档导出的下载地址，打开时须以本人账号登录。",
        PARTICIPANTS,
        ExportId,
        request_export_download,
    ),
    tool(
        "request_assessment_export",
        "取得授权范围内的考核成绩 CSV 下载地址，打开时须以本人账号登录。",
        PARTICIPANTS,
        TaskId,
        request_assessment_export,
        confirm=True,
    ),
    tool(
        "list_audit_logs",
        "分页查看当前业务对象范围内最近 1000 条审计日志。",
        PARTICIPANTS,
        Page,
        list_audit_logs,
    ),
    tool(
        "get_workspace_status",
        "查看后台工作进程在线状态、存储和上传限制。",
        ALL,
        Empty,
        get_workspace_status,
    ),
    tool(
        "list_review_operations",
        "运维人员分页查看年度报告审核故障队列。",
        OPERATOR,
        Page,
        list_review_operations,
    ),
    tool(
        "retry_review_operation",
        "运维人员确认重新启动故障队列中的年度报告审核。",
        OPERATOR,
        OperationId,
        retry_review_operation,
        confirm=True,
    ),
    tool(
        "get_ai_capabilities",
        "读取当前审核工作流、模型和 OCR 的可用状态。",
        ALL,
        Empty,
        get_ai_capabilities,
    ),
    tool(
        "get_event",
        "查看授权申报关联的后台事件类型和状态。",
        PARTICIPANTS,
        EventId,
        get_event,
    ),
)
