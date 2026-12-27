"""Use the existing authorised teacher queries without invoking a conversation engine."""

from pydantic import Field
from sqlalchemy import select

from ..db import QueryRun
from ..teacher_agent.contract import SurfaceAction
from ..teacher_agent.conversation import drilldown_spec, replay_result
from ..teacher_agent.mcp_tools import PUBLIC_TOOLS, ToolDescription, call_tool
from ..teacher_agent.query_runs import query_scope, record_run
from .contracts import STAFF, Arguments, Context, Tool, tool


class History(Arguments):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class Run(Arguments):
    run_id: str = Field(min_length=1, max_length=36)


class DrillDown(Run):
    action: SurfaceAction


def _list(ctx: Context, args: History) -> object:
    _, digest = query_scope(ctx.session, ctx.user)
    rows = (
        ctx.session.execute(
            select(
                QueryRun.id, QueryRun.domain, QueryRun.operation, QueryRun.data_as_of
            )
            .where(QueryRun.teacher_id == ctx.user.id, QueryRun.scope_digest == digest)
            .order_by(QueryRun.created_at.desc(), QueryRun.id.desc())
            .offset(args.offset)
            .limit(args.limit + 1)
        )
        .mappings()
        .all()
    )
    return {
        "items": [dict(row) for row in rows[: args.limit]],
        "has_more": len(rows) > args.limit,
    }


def _get(ctx: Context, args: Run) -> object:
    return replay_result(ctx.session, ctx.user, args.run_id).model_dump(
        mode="json", by_alias=True
    )


def _drill(ctx: Context, args: DrillDown) -> object:
    scope = query_scope(ctx.session, ctx.user)
    spec = drilldown_spec(ctx.session, ctx.user, args.run_id, args.action, scope)
    result = record_run(ctx.session, ctx.user, spec, scope, parent_run_id=args.run_id)
    return result.model_dump(mode="json", by_alias=True)


def _query(spec: ToolDescription) -> Tool:
    def query(ctx: Context, arguments: dict[str, object]) -> object:
        return call_tool(ctx.session, ctx.user, spec["name"], arguments, ctx.base_url)

    return Tool(spec["name"], spec["description"], STAFF, spec["inputSchema"], query)


TOOLS = (
    *(_query(spec) for spec in PUBLIC_TOOLS),
    tool(
        "list_query_runs",
        "查询自己在当前指导范围内保存的历史查询。",
        STAFF,
        History,
        _list,
    ),
    tool("get_query_run", "按历史查询 ID 读取原查询结果。", STAFF, Run, _get),
    tool("drill_down_query", "按历史查询的分组或指标下钻。", STAFF, DrillDown, _drill),
)
