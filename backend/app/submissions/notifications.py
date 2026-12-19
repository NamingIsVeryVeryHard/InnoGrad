"""Persistent review notifications for ordinary achievement submissions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, cast

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from typing_extensions import TypedDict

from ..db import ReviewNotification, Submission, User, Version, now, uid
from .forms import ACHIEVEMENT_KINDS, submission_display_title

ReviewNotificationOutcome = Literal["archived", "returned", "institution_required"]

_OUTCOMES: dict[str, ReviewNotificationOutcome] = {
    "archived": "archived",
    "returned": "returned",
    "institution_required": "institution_required",
}


class ReviewNotificationItem(TypedDict):
    id: str
    submission_id: str
    version_id: str
    version_number: int
    title: str
    outcome: ReviewNotificationOutcome
    created_at: str
    read: bool


def _version_title(kind: str, snapshot: object) -> str:
    form: dict[str, object] = {}
    if isinstance(snapshot, Mapping):
        raw_form: object = cast(Mapping[object, object], snapshot).get("form")
        if isinstance(raw_form, Mapping):
            form = {
                str(key): value
                for key, value in cast(Mapping[object, object], raw_form).items()
            }
    return submission_display_title(kind, form)


def record_review_notification(
    session: Session,
    sub: Submission,
    version_id: str,
    outcome: ReviewNotificationOutcome,
) -> None:
    """Persist an idempotent review notification deduplicated by (version_id, outcome)."""
    if sub.kind not in ACHIEVEMENT_KINDS:
        return
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = (
        insert(ReviewNotification)
        .values(
            id=uid(),
            user_id=sub.student_id,
            submission_id=sub.id,
            version_id=version_id,
            outcome=outcome,
            created_at=now(),
            read_at=None,
        )
        .on_conflict_do_nothing(
            index_elements=[
                ReviewNotification.version_id,
                ReviewNotification.outcome,
            ]
        )
    )
    session.execute(statement)


def list_review_notifications(
    session: Session, user: User
) -> list[ReviewNotificationItem]:
    """Return the authenticated user's review notifications, newest first."""
    rows = session.execute(
        select(ReviewNotification, Submission.kind, Version)
        .join(Submission, Submission.id == ReviewNotification.submission_id)
        .join(Version, Version.id == ReviewNotification.version_id)
        .where(
            ReviewNotification.user_id == user.id,
            Submission.student_id == user.id,
        )
        .order_by(ReviewNotification.created_at.desc(), ReviewNotification.id.desc())
    ).all()
    items: list[ReviewNotificationItem] = []
    for notification, kind, version in rows:
        outcome = _OUTCOMES.get(notification.outcome)
        if outcome is None:
            continue
        items.append(
            {
                "id": notification.id,
                "submission_id": notification.submission_id,
                "version_id": notification.version_id,
                "version_number": int(version.number),
                "title": _version_title(kind, cast(object, version.snapshot)),
                "outcome": outcome,
                "created_at": notification.created_at,
                "read": notification.read_at is not None,
            }
        )
    return items


def mark_review_notification_read(
    session: Session, user: User, notification_id: str
) -> bool:
    """Mark an owned review notification as read idempotently."""
    existing = session.scalar(
        select(ReviewNotification)
        .join(Submission, Submission.id == ReviewNotification.submission_id)
        .where(
            ReviewNotification.id == notification_id,
            ReviewNotification.user_id == user.id,
            Submission.student_id == user.id,
        )
    )
    if existing is None:
        return False
    if existing.read_at is None:
        session.execute(
            update(ReviewNotification)
            .where(
                ReviewNotification.id == notification_id,
                ReviewNotification.user_id == user.id,
                ReviewNotification.read_at.is_(None),
            )
            .values(read_at=now())
        )
        session.commit()
    return True
