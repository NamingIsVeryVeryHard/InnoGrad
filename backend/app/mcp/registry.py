"""Role-filtered MCP tool catalog."""

from copy import deepcopy
from functools import cache
from typing import cast

from fastapi import HTTPException

from ..intake import jobs, papers, portfolio_tools, students
from . import business, commands, grants, teachers
from .contracts import ALL, Context, Empty, Tool, tool


def _identity(ctx: Context, _: Empty) -> object:
    return {
        "id": ctx.user.id,
        "name": ctx.user.name,
        "role": ctx.user.role,
        "client_id": ctx.client_id,
    }


def _registry() -> dict[str, Tool]:
    catalog: dict[str, Tool] = {}
    for spec in (
        tool("get_my_context", "读取当前授权用户的身份和角色。", ALL, Empty, _identity),
        commands.STATUS,
        *grants.TOOLS,
        *jobs.TOOLS,
        *portfolio_tools.TOOLS,
        *students.TOOLS,
        *papers.TOOLS,
        *teachers.TOOLS,
        *business.TOOLS,
    ):
        if spec.name in catalog or (spec.confirm and not spec.write):
            raise ValueError(f"Invalid MCP registration: {spec.name}")
        catalog[spec.name] = spec
    return catalog


REGISTRY = _registry()


def lookup(name: str, role: str, writable: bool) -> Tool:
    spec = REGISTRY.get(name)
    if not spec or role not in spec.roles or (spec.write and not writable):
        raise HTTPException(403, "当前授权范围无法使用此工具")
    return spec


def _describe(spec: Tool) -> dict[str, object]:
    schema = deepcopy(spec.schema)
    description = spec.description
    if spec.write:
        properties = cast(dict[str, object], schema.setdefault("properties", {}))
        required = cast(list[str], schema.setdefault("required", []))
        properties["idempotency_key"] = {
            "type": "string",
            "minLength": 1,
            "maxLength": 100,
            "description": "为每个新操作生成唯一键。同一操作重试时原样复用。",
        }
        required.append("idempotency_key")
    if spec.confirm:
        description += " 返回本人确认链接，确认后生效。用 get_confirmation 查询回执。"
    return {
        "name": spec.name,
        "description": description,
        "inputSchema": schema,
        "annotations": {
            "readOnlyHint": not spec.write,
            "idempotentHint": True,
            "destructiveHint": spec.confirm,
            "openWorldHint": spec.name == "lookup_doi",
        },
    }


@cache
def catalog(role: str, writable: bool) -> list[dict[str, object]]:
    return [
        _describe(spec)
        for spec in REGISTRY.values()
        if role in spec.roles and (writable or not spec.write)
    ]
