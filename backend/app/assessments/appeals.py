"""Grade appeals and teacher resolutions for confirmed scholarship and midterm assessments."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from typing_extensions import TypedDict

from .. import access
from ..access import Input, authenticated, error, get_session
from ..db import (
    Archive,
    AssessmentAppeal,
    AssessmentReview,
    Audit,
    Submission,
    Task,
    User,
    Version,
    now,
    uid,
)
from ..submissions import commands
from . import rules
from .api import DimensionInput
from .rules import ASSESSMENT_KINDS

router = APIRouter()

_GRADED_STATUSES = frozenset({"approved", "archived"})

_GetSubFn = Callable[[Session, User, str], Submission]
_ReplayFn = Callable[
    [Session, Request, User, dict[str, object]],
    tuple[dict[str, object] | None, dict[str, str] | None],
]
_FinishFn = Callable[
    [Session, dict[str, str] | None, dict[str, object]], dict[str, object]
]
_CasFn = Callable[[Session, Submission, int], None]
_FinalResultFn = Callable[[str, object, object], dict[str, object]]


def _attr(obj: object, name: str) -> object:
    return getattr(obj, name)


_get_sub = cast(_GetSubFn, _attr(access, "get_sub"))
_replay = cast(_ReplayFn, _attr(access, "replay"))
_finish = cast(_FinishFn, _attr(access, "finish"))
_cas = cast(_CasFn, _attr(commands, "cas"))
_final_result = cast(_FinalResultFn, _attr(rules, "final_result"))


class AppealInput(Input):
    version_id: str
    expected_lock_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=5000)


class ResolveAppealInput(Input):
    version_id: str
    expected_lock_version: int = Field(ge=0)
    appeal_id: str
    note: str = Field(min_length=1, max_length=5000)
    scores: dict[str, float] | None = None
    dimensions: list[DimensionInput] | None = Field(default=None, max_length=8)


class AppealRecord(TypedDict):
    id: str
    version_id: str
    version_number: int | None
    is_current_version: bool
    reason: str
    response: str | None
    original_result: dict[str, object]
    updated_result: dict[str, object] | None
    created_at: str


class AppealView(TypedDict):
    version_id: str | None
    can_appeal: bool
    can_resolve: bool
    appeals: list[AppealRecord]


@dataclass(frozen=True)
class _ScorePayload:
    scores: dict[str, float]
    dimensions: list[DimensionInput]


def pending(session: Session, version_id: str | None) -> bool:
    """Return True if the given submission version has an unresolved grade appeal."""
    if not version_id:
        return False
    row = session.scalar(
        select(AssessmentAppeal.id)
        .where(
            AssessmentAppeal.version_id == version_id,
            AssessmentAppeal.status == "pending",
        )
        .limit(1)
    )
    return row is not None


def _pending_submission_appeal(session: Session, submission_id: str) -> bool:
    row = session.scalar(
        select(AssessmentAppeal.id)
        .where(
            AssessmentAppeal.submission_id == submission_id,
            AssessmentAppeal.status == "pending",
        )
        .limit(1)
    )
    return row is not None


def _assessment_submission(session: Session, user: User, ident: str) -> Submission:
    sub = _get_sub(session, user, ident)
    if sub.kind not in ASSESSMENT_KINDS:
        error(422, "此材料不属于奖学金或中期考核")
    return sub


def _effective_version_id(session: Session, sub: Submission) -> str | None:
    if sub.status == "approved":
        return sub.current_version_id
    if sub.effective_archive_id:
        archive = session.get(Archive, sub.effective_archive_id)
        if archive is not None:
            return archive.version_id
    return sub.current_version_id


def _graded_review(
    session: Session, sub: Submission
) -> tuple[str | None, AssessmentReview | None]:
    version_id = _effective_version_id(session, sub)
    if version_id is None or sub.status not in _GRADED_STATUSES:
        return version_id, None
    review = session.scalar(
        select(AssessmentReview).where(AssessmentReview.version_id == version_id)
    )
    if review is None or review.conclusion == "returned":
        return version_id, None
    return version_id, review


def _result_copy(raw: object) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        return {}
    return copy.deepcopy(
        {str(key): value for key, value in cast(Mapping[object, object], raw).items()}
    )


def _review_result(review: AssessmentReview) -> dict[str, object]:
    return _result_copy(_attr(review, "result"))


def _serialize_appeal(
    row: AssessmentAppeal,
    *,
    version_number: int | None,
    is_current_version: bool,
) -> AppealRecord:
    return {
        "id": row.id,
        "version_id": row.version_id,
        "version_number": version_number,
        "is_current_version": is_current_version,
        "reason": row.reason,
        "response": row.response,
        "original_result": row.original_result,
        "updated_result": row.updated_result,
        "created_at": row.created_at,
    }


def _recalculate_result(
    sub: Submission,
    version: Version,
    review: AssessmentReview,
    body: ResolveAppealInput,
) -> tuple[dict[str, object], str]:
    payload = _ScorePayload(
        scores=body.scores or {},
        dimensions=body.dimensions or [],
    )
    snapshot = _result_copy(_attr(version, "snapshot"))
    try:
        raw_result = _final_result(sub.kind, payload, snapshot.get("requirements"))
    except ValueError as exc:
        error(422, str(exc))
    updated = _result_copy(raw_result)
    existing = _review_result(review)
    if "original_suggestion" in existing:
        updated["original_suggestion"] = existing["original_suggestion"]
    if sub.kind == "scholarship":
        conclusion = "scored"
    else:
        total = updated.get("total")
        passed = isinstance(total, (int, float)) and total >= 60
        conclusion = "passed" if passed else "failed"
    return updated, conclusion


@router.get("/api/v1/submissions/{ident}/assessment/appeal")
def get_appeals(
    ident: str,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> AppealView:
    sub = _assessment_submission(session, user, ident)
    version_id, review = _graded_review(session, sub)
    rows = list(
        session.scalars(
            select(AssessmentAppeal)
            .where(AssessmentAppeal.submission_id == sub.id)
            .order_by(AssessmentAppeal.created_at, AssessmentAppeal.id)
        )
    )
    version_ids = {row.version_id for row in rows}
    version_numbers: dict[str, int] = (
        {
            vid: number
            for vid, number in session.execute(
                select(Version.id, Version.number).where(Version.id.in_(version_ids))
            ).all()
        }
        if version_ids
        else {}
    )
    task = session.get(Task, sub.task_id) if sub.task_id else None
    has_any_pending = any(row.status == "pending" for row in rows)
    has_current_pending = any(
        row.version_id == version_id and row.status == "pending" for row in rows
    )
    return {
        "version_id": version_id,
        "can_appeal": bool(
            review is not None
            and task is not None
            and not task.published_at
            and user.role == "student"
            and sub.student_id == user.id
            and not has_any_pending
        ),
        "can_resolve": bool(
            review is not None
            and task is not None
            and not task.published_at
            and user.role == "teacher"
            and sub.reviewer_id == user.id
            and has_current_pending
        ),
        "appeals": [
            _serialize_appeal(
                row,
                version_number=version_numbers.get(row.version_id),
                is_current_version=(
                    version_id is not None and row.version_id == version_id
                ),
            )
            for row in rows
        ],
    }


@router.post("/api/v1/submissions/{ident}/assessment/appeal")
def create_appeal(
    ident: str,
    body: AppealInput,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    sub = _assessment_submission(session, user, ident)
    if user.role != "student" or sub.student_id != user.id:
        error(403, "只有提交本人可以发起成绩申诉")
    old, idem = _replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    commands.editable_assessment_task(session, sub)
    version_id, review = _graded_review(session, sub)
    if review is None or version_id is None:
        error(409, "当前版本尚未核定成绩，不能发起申诉")
    if body.version_id != version_id:
        error(409, "该版本不是当前有效核定版本，请刷新")
    if pending(session, version_id) or _pending_submission_appeal(session, sub.id):
        error(409, "当前版本已有待处理的成绩申诉")
    _cas(session, sub, body.expected_lock_version)
    session.refresh(sub)
    current_version_id, current_review = _graded_review(session, sub)
    if (
        current_review is None
        or current_version_id != version_id
        or current_review.conclusion == "returned"
    ):
        error(409, "当前版本尚未核定成绩，不能发起申诉")
    if pending(session, version_id) or _pending_submission_appeal(session, sub.id):
        error(409, "当前版本已有待处理的成绩申诉")
    current_review = session.get(
        AssessmentReview, current_review.id, populate_existing=True
    )
    if current_review is None or current_review.conclusion == "returned":
        error(409, "当前版本尚未核定成绩，不能发起申诉")
    version = session.get(Version, version_id)
    appeal = AssessmentAppeal(
        id=uid(),
        submission_id=sub.id,
        version_id=version_id,
        student_id=user.id,
        reason=body.reason,
        status="pending",
        original_result=_review_result(current_review),
        updated_result=None,
        created_at=now(),
    )
    session.add_all(
        [
            appeal,
            Audit(
                actor_id=user.id,
                action="assessment.appeal_created",
                object_id=appeal.id,
            ),
        ]
    )
    response: dict[str, object] = {
        **_serialize_appeal(
            appeal,
            version_number=version.number if version is not None else None,
            is_current_version=True,
        ),
        "lock_version": sub.lock_version,
    }
    return _finish(session, idem, response)


@router.post("/api/v1/submissions/{ident}/assessment/appeal/resolve")
def resolve_appeal(
    ident: str,
    body: ResolveAppealInput,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    sub = _assessment_submission(session, user, ident)
    if user.role != "teacher" or sub.reviewer_id != user.id:
        error(403, "只有任务指定且仍有指导权限的复核教师可处理成绩申诉")
    old, idem = _replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    commands.editable_assessment_task(session, sub)
    version_id, review = _graded_review(session, sub)
    if review is None or version_id is None:
        error(409, "当前版本尚未核定成绩或状态已变化")
    if body.version_id != version_id:
        error(409, "该版本不是当前有效核定版本，请刷新")
    appeal = session.get(AssessmentAppeal, body.appeal_id, populate_existing=True)
    if (
        appeal is None
        or appeal.submission_id != sub.id
        or appeal.version_id != version_id
    ):
        error(404, "申诉记录不存在")
    if appeal.status != "pending":
        error(409, "该申诉已处理，请刷新")
    version = session.get(Version, version_id)
    if version is None:
        error(404, "提交版本不存在")
    has_updates = bool(body.scores) or bool(body.dimensions)
    if has_updates:
        updated_result, conclusion = _recalculate_result(sub, version, review, body)
    else:
        updated_result = _result_copy(appeal.original_result)
        conclusion = review.conclusion
    _cas(session, sub, body.expected_lock_version)
    session.refresh(sub)
    current_version_id, current_review = _graded_review(session, sub)
    if current_review is None or current_version_id != version_id:
        error(409, "当前版本尚未核定成绩或状态已变化")
    resolved_at = now()
    claimed = cast(
        CursorResult[object],
        session.execute(
            update(AssessmentAppeal)
            .where(
                AssessmentAppeal.id == appeal.id,
                AssessmentAppeal.status == "pending",
            )
            .values(
                status="resolved",
                response=body.note,
                resolved_by=user.id,
                updated_result=updated_result,
                resolved_at=resolved_at,
            )
            .execution_options(synchronize_session="fetch")
        ),
    )
    if claimed.rowcount != 1:
        error(409, "该申诉已处理，请刷新")
    if has_updates:
        review.result = _result_copy(updated_result)
        review.conclusion = conclusion
    session.add(
        Audit(
            actor_id=user.id,
            action="assessment.appeal_resolved",
            object_id=appeal.id,
            result="adjusted" if has_updates else "upheld",
        )
    )
    response: dict[str, object] = {
        "id": appeal.id,
        "version_id": version_id,
        "version_number": version.number,
        "is_current_version": True,
        "reason": appeal.reason,
        "response": body.note,
        "original_result": appeal.original_result,
        "updated_result": updated_result,
        "conclusion": conclusion,
        "created_at": appeal.created_at,
        "resolved_at": resolved_at,
        "lock_version": sub.lock_version,
    }
    return _finish(session, idem, response)
