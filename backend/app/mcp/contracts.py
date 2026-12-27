"""Shared boundary for synchronous, transaction-scoped application tools."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..db import User


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Empty(Arguments):
    pass


@dataclass(frozen=True)
class Context:
    session: Session
    user: User
    root: Path
    base_url: str
    app: FastAPI | None = field(default=None, kw_only=True)
    client_id: str = field(default="worker", kw_only=True)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    roles: frozenset[str]
    schema: dict[str, object]
    execute: Callable[[Context, dict[str, object]], object]
    write: bool = False
    confirm: bool = False
    inputs: type[BaseModel] | None = None


I = TypeVar("I", bound=BaseModel)
ALL = frozenset({"manager", "teacher", "student", "operator"})
STAFF = frozenset({"manager", "teacher"})
STUDENT = frozenset({"student"})
MANAGER = frozenset({"manager"})


def tool(
    name: str,
    description: str,
    roles: frozenset[str],
    model: type[I],
    handler: Callable[[Context, I], object],
    *,
    write: bool = False,
    confirm: bool = False,
) -> Tool:
    def execute(context: Context, arguments: dict[str, object]) -> object:
        return handler(context, model.model_validate(arguments))

    return Tool(
        name,
        description,
        roles,
        model.model_json_schema(),
        execute,
        write or confirm,
        confirm,
        model,
    )
