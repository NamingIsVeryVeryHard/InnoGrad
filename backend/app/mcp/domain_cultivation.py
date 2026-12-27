"""Scoped people, cultivation rules, assignments and workbench summaries."""

from collections.abc import Callable, Mapping, Sequence
from typing import cast

from fastapi import Request
from sqlalchemy.orm import Session

from .. import cultivation, workbench
from ..db import User
from .contracts import MANAGER, Context, Empty, Tool, tool
from .domain_common import PARTICIPANTS, ListEndpoint, Page, page
from .requests import command_request

_people = cast(ListEndpoint, cultivation.people)
_rules = cast(ListEndpoint, cultivation.rules)
_tasks = cast(ListEndpoint, cultivation.tasks)
_summary = cast(Callable[[User, Session], dict[str, object]], workbench.summary)
_publish_rule = cast(
    Callable[[cultivation.RuleInput, Request, User, Session], object],
    cultivation.publish_rule,
)
_create_task = cast(
    Callable[[cultivation.TaskInput, Request, User, Session], object],
    cultivation.create_task,
)


def list_people(ctx: Context, args: Page) -> object:
    return page(_people(ctx.user, ctx.session), args)


def list_rules(ctx: Context, args: Page) -> object:
    return page(_rules(ctx.user, ctx.session), args)


def publish_rule(ctx: Context, args: cultivation.RuleInput) -> object:
    request = command_request(ctx, "POST", "/api/v1/rules")
    return _publish_rule(args, request, ctx.user, ctx.session)


def create_task(ctx: Context, args: cultivation.TaskInput) -> object:
    request = command_request(ctx, "POST", "/api/v1/cultivation-tasks")
    return _create_task(args, request, ctx.user, ctx.session)


def list_my_tasks(ctx: Context, args: Page) -> object:
    return page(_tasks(ctx.user, ctx.session), args)


def get_workbench_summary(ctx: Context, _: Empty) -> dict[str, object]:
    summary = _summary(ctx.user, ctx.session)
    # These previews are SQLAlchemy RowMapping objects in the HTTP handler.
    for key in ("tasks", "students"):
        rows = cast(Sequence[Mapping[str, object]], summary[key])
        summary[key] = [dict(row) for row in rows]
    return summary


TOOLS: tuple[Tool, ...] = (
    tool(
        "list_people",
        "分页查找本人和有效指导关系内的人员 ID、姓名和角色。",
        PARTICIPANTS,
        Page,
        list_people,
    ),
    tool(
        "list_rules",
        "分页查看可用于培养任务的规则版本和要求。",
        PARTICIPANTS,
        Page,
        list_rules,
    ),
    tool(
        "publish_rule",
        "确认发布新的年度培养报告规则版本。",
        MANAGER,
        cultivation.RuleInput,
        publish_rule,
        confirm=True,
    ),
    tool(
        "create_cultivation_task",
        "确认发布年度报告、中期考核或奖学金任务，指定规则、复核教师、学生和带时区的截止时间。",
        MANAGER,
        cultivation.TaskInput,
        create_task,
        confirm=True,
    ),
    tool(
        "list_my_tasks",
        "分页列出本人受派、创建或负责复核的任务及当前范围内的学生。",
        PARTICIPANTS,
        Page,
        list_my_tasks,
    ),
    tool(
        "get_workbench_summary",
        "查看本人工作台的任务进度、待办、归档和提醒摘要。",
        PARTICIPANTS,
        Empty,
        get_workbench_summary,
    ),
)
