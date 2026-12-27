"""Growth plans, archived portrait guidance, reminders and warnings."""

import json
from collections.abc import Callable
from typing import cast
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy.orm import Session

from ..db import User
from ..growth import entries, overview, portraits, reminders, warnings
from .contracts import STAFF, Context, Tool, tool
from .domain_common import (
    PARTICIPANTS,
    Identifier,
    ListEndpoint,
    LockVersion,
    Page,
    StudentId,
    body_without,
    page,
    paged_report,
)
from .requests import command_request

_growth = cast(
    Callable[[str, str | None, User, Session], dict[str, object]], entries.growth
)
_create = cast(
    Callable[[str, entries.EntryInput, Request, User, Session], object],
    entries.create_entry,
)
_complete = cast(
    Callable[[str, entries.CompleteInput, User, Session], object], entries.complete
)
_revise = cast(
    Callable[[str, entries.PlanInput, User, Session], object], entries.revise_plan
)
_overview = cast(
    Callable[[str | None, User, Session], dict[str, object]], overview.overview
)
_guidance = cast(
    Callable[[str, User, Session], JSONResponse], portraits.portrait_guidance
)
_compare = cast(
    Callable[[str, str, str, User, Session], JSONResponse], portraits.portrait_compare
)
_alerts = cast(ListEndpoint, reminders.alerts)
_remind = cast(
    Callable[[reminders.ReminderInput, Request, User, Session], object],
    reminders.remind,
)
_follow = cast(
    Callable[[str, reminders.FollowInput, User, Session], object], reminders.follow
)
_warnings = cast(ListEndpoint, warnings.warnings)
_action = cast(
    Callable[[str, warnings.WarningInput, Request, User, Session], object],
    warnings.warning_action,
)


class GrowthOverview(Page):
    period: str | None = Field(default=None, min_length=1, max_length=80)


class GrowthEntries(StudentId, GrowthOverview):
    pass


class CreateEntry(entries.EntryInput, StudentId):
    pass


class CompleteEntry(entries.CompleteInput):
    entry_id: Identifier
    expected_lock_version: LockVersion


class RevisePlan(entries.PlanInput):
    entry_id: Identifier
    expected_lock_version: LockVersion


class ComparePortraits(StudentId):
    from_period: str = Field(min_length=1, max_length=80)
    to_period: str = Field(min_length=1, max_length=80)


class FollowAlert(reminders.FollowInput):
    alert_id: Identifier
    expected_lock_version: LockVersion


class WarningAction(warnings.WarningInput):
    warning_id: Identifier


def list_growth_entries(ctx: Context, args: GrowthEntries) -> object:
    data = _growth(args.student_id, args.period, ctx.user, ctx.session)
    return paged_report(data, "entries", args)


def create_growth_entry(ctx: Context, args: CreateEntry) -> object:
    path = f"/api/v1/students/{quote(args.student_id, safe='')}/growth"
    body = body_without(entries.EntryInput, args, "student_id")
    return _create(
        args.student_id, body, command_request(ctx, "POST", path), ctx.user, ctx.session
    )


def complete_growth_entry(ctx: Context, args: CompleteEntry) -> object:
    body = body_without(entries.CompleteInput, args, "entry_id")
    return _complete(args.entry_id, body, ctx.user, ctx.session)


def revise_growth_plan(ctx: Context, args: RevisePlan) -> object:
    body = body_without(entries.PlanInput, args, "entry_id")
    return _revise(args.entry_id, body, ctx.user, ctx.session)


def get_growth_overview(ctx: Context, args: GrowthOverview) -> object:
    data = _overview(args.period, ctx.user, ctx.session)
    return paged_report(data, "items", args)


def get_portrait_guidance(ctx: Context, args: StudentId) -> object:
    response = _guidance(args.student_id, ctx.user, ctx.session)
    return json.loads(bytes(response.body))


def compare_portraits(ctx: Context, args: ComparePortraits) -> object:
    response = _compare(
        args.student_id, args.from_period, args.to_period, ctx.user, ctx.session
    )
    return json.loads(bytes(response.body))


def list_alerts(ctx: Context, args: Page) -> object:
    return page(_alerts(ctx.user, ctx.session), args)


def send_reminder(ctx: Context, args: reminders.ReminderInput) -> object:
    request = command_request(ctx, "POST", "/api/v1/alerts")
    return _remind(args, request, ctx.user, ctx.session)


def follow_alert(ctx: Context, args: FollowAlert) -> object:
    body = body_without(reminders.FollowInput, args, "alert_id")
    return _follow(args.alert_id, body, ctx.user, ctx.session)


def list_warnings(ctx: Context, args: Page) -> object:
    return page(_warnings(ctx.user, ctx.session), args)


def record_warning_action(ctx: Context, args: WarningAction) -> object:
    path = f"/api/v1/warnings/{quote(args.warning_id, safe='')}/actions"
    body = body_without(warnings.WarningInput, args, "warning_id")
    return _action(
        args.warning_id, body, command_request(ctx, "POST", path), ctx.user, ctx.session
    )


TOOLS: tuple[Tool, ...] = (
    tool(
        "list_growth_entries",
        "分页查看指定学生的成长记录 entries、研究计划和有效材料来源，可指定学年。",
        PARTICIPANTS,
        GrowthEntries,
        list_growth_entries,
    ),
    tool(
        "create_growth_entry",
        "创建研究目标、里程碑或反思。授权教师也可创建反馈和有归档原文依据的观察。",
        PARTICIPANTS,
        CreateEntry,
        create_growth_entry,
        write=True,
    ),
    tool(
        "complete_growth_entry",
        "将有权修改的目标或里程碑标记为已完成或计划中。",
        PARTICIPANTS,
        CompleteEntry,
        complete_growth_entry,
        write=True,
    ),
    tool(
        "revise_growth_plan",
        "按当前版本修改目标或里程碑的标题、内容和到期日。",
        PARTICIPANTS,
        RevisePlan,
        revise_growth_plan,
        write=True,
    ),
    tool(
        "get_growth_overview",
        "按学年分页汇总当前范围内学生的成长、材料覆盖和待跟进情况。",
        PARTICIPANTS,
        GrowthOverview,
        get_growth_overview,
    ),
    tool(
        "get_portrait_guidance",
        "查看指定学生基于已归档材料的画像指导、历史和预警。",
        PARTICIPANTS,
        StudentId,
        get_portrait_guidance,
    ),
    tool(
        "compare_portraits",
        "对比同一学生两个指定学年的已归档画像及依据。",
        PARTICIPANTS,
        ComparePortraits,
        compare_portraits,
    ),
    tool(
        "list_alerts",
        "分页查看授权范围内的站内提醒和跟进状态。",
        PARTICIPANTS,
        Page,
        list_alerts,
    ),
    tool(
        "send_reminder",
        "确认向授权范围内的学生发送站内提醒，可关联培养任务。",
        STAFF,
        reminders.ReminderInput,
        send_reminder,
        confirm=True,
    ),
    tool(
        "follow_alert",
        "按当前版本反馈或完成一条站内提醒。",
        PARTICIPANTS,
        FollowAlert,
        follow_alert,
        write=True,
    ),
    tool(
        "list_warnings",
        "分页查看授权范围内的预警、依据和处置历史。",
        PARTICIPANTS,
        Page,
        list_warnings,
    ),
    tool(
        "record_warning_action",
        "记录教师对活跃预警的跟进、解除或忽略意见。expected_revision 使用预警当前 revision。",
        STAFF,
        WarningAction,
        record_warning_action,
        write=True,
    ),
)
