"""Parameter and result adapters shared by the business tool domains."""

from collections.abc import Callable, Sequence
from typing import Annotated, TypeVar, cast
from urllib.parse import quote

from fastapi import Request
from pydantic import AliasChoices, BaseModel, Field
from sqlalchemy.orm import Session

from ..db import User
from .contracts import STAFF, STUDENT, Arguments, Context
from .requests import command_request

PARTICIPANTS = STAFF | STUDENT
TEACHER = frozenset({"teacher"})
OPERATOR = frozenset({"operator"})

ListEndpoint = Callable[[User, Session], Sequence[object]]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
LockVersion = Annotated[
    int,
    Field(
        ge=0,
        strict=True,
        validation_alias=AliasChoices("expected_version", "expected_lock_version"),
        description="当前 lock_version，来自相应读取工具。",
    ),
]


class SubmissionId(Arguments):
    submission_id: Identifier


class StudentId(Arguments):
    student_id: Identifier


class TaskId(Arguments):
    task_id: Identifier


class Page(Arguments):
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=50, ge=1, le=100, strict=True)


def page(rows: Sequence[object], args: Page) -> dict[str, object]:
    end = args.offset + args.limit
    return {
        "items": list(rows[args.offset : end]),
        "next_offset": end if end < len(rows) else None,
    }


def paged_report(report: dict[str, object], key: str, args: Page) -> dict[str, object]:
    """Retain report metadata and the original collection key."""
    subset = page(cast(Sequence[object], report[key]), args)
    return {**report, key: subset["items"], "next_offset": subset["next_offset"]}


B = TypeVar("B", bound=BaseModel)


def body_without(model: type[B], args: BaseModel, *path_fields: str) -> B:
    return model.model_validate(
        args.model_dump(exclude=set(path_fields), exclude_unset=True)
    )


def submission_request(ctx: Context, ident: str, action: str) -> Request:
    return command_request(
        ctx, "POST", f"/api/v1/submissions/{quote(ident, safe='')}/{action}"
    )
