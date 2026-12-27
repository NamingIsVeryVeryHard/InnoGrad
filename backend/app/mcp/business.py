"""Allowlisted business tools shared by the MCP gateway and the workspace."""

from dataclasses import replace

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from ..submissions.commands import CommandError
from . import (
    domain_assessments,
    domain_cultivation,
    domain_growth,
    domain_operations,
    domain_submissions,
)
from .contracts import Context, Tool


def _adapt_errors(item: Tool) -> Tool:
    """Match the API's error handling when invoking domain commands directly."""

    def execute(ctx: Context, arguments: dict[str, object]) -> object:
        try:
            return item.execute(ctx, arguments)
        except CommandError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        except IntegrityError as exc:
            raise HTTPException(409, "记录已被处理或违反唯一约束，请刷新重试") from exc

    return replace(item, execute=execute)


TOOLS: tuple[Tool, ...] = tuple(
    _adapt_errors(item)
    for domain in (
        domain_submissions,
        domain_cultivation,
        domain_assessments,
        domain_growth,
        domain_operations,
    )
    for item in domain.TOOLS
)
