"""Small, authorized read projections for the workbench."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from .access import authenticated, get_session, get_sub, supervised_students
from .db import Assignment, FollowUp, StudentProfile, Submission, Task, User, Version
from .growth.warnings import warnings_for
from .submissions import annual
from .submissions.queries import current_review_rows, review_todo_scope

router = APIRouter(prefix="/api/v1/workbench")

TODO_STATUSES = {
    "all": ("pending_review", "returned", "draft"),
    "pending": ("pending_review",),
    "returned": ("returned",),
}
TITLE_FIELDS = (
    "title",
    "software_name",
    "project_name",
    "competition_name",
    "activity_name",
)
DEDUPE_FIELDS = ("competition_key", "exchange_key", "external_article_key")


def _student_scope(user):
    if user.role == "student":
        return select(User.id).where(User.id == user.id)
    if user.role in ("teacher", "manager"):
        return supervised_students(user)
    return select(User.id).where(User.id.is_(None))


def _submission_scope(user, students):
    allowed = Submission.student_id.in_(students)
    if user.role == "student":
        return allowed
    return allowed & Submission.current_version_id.is_not(None)


def _version_join():
    return and_(
        Version.submission_id == Submission.id,
        Version.id == Submission.current_version_id,
    )


def _form_value(user, field):
    draft = Submission.draft["form"][field].as_string()
    frozen = Version.snapshot["form"][field].as_string()
    return case(
        (
            and_(
                Submission.student_id == user.id,
                or_(Submission.status.in_(("draft", "returned")), Version.id.is_(None)),
            ),
            draft,
        ),
        else_=frozen,
    )


def _preview(session, user, allowed, statuses, annual_views):
    ordered = (
        select(Submission.id)
        .where(allowed, Submission.status.in_(statuses))
        .order_by(Submission.created_at.desc(), Submission.id)
        .limit(4)
    )
    fields = (
        *TITLE_FIELDS,
        "award_level",
        "proof_mode",
        "publicity_url",
        "participation_mode",
    )
    has_files = case(
        (
            and_(
                Submission.student_id == user.id,
                or_(Submission.status.in_(("draft", "returned")), Version.id.is_(None)),
            ),
            Submission.draft["file_ids"],
        ),
        else_=Version.snapshot["file_ids"],
    )
    rows = session.execute(
        select(
            Submission.id,
            Submission.student_id,
            Submission.kind,
            Submission.status,
            Submission.reviewer_id,
            Version.number.label("version_number"),
            has_files.label("file_ids"),
            *(_form_value(user, field).label(field) for field in fields),
        )
        .outerjoin(Version, _version_join())
        .where(Submission.id.in_(ordered))
        .order_by(Submission.created_at.desc(), Submission.id)
    ).mappings()
    return [
        {
            "id": row.id,
            "student_id": row.student_id,
            "kind": row.kind,
            "status": row.status,
            "reviewer_id": row.reviewer_id,
            "version_number": row.version_number,
            "has_files": bool(row.file_ids),
            "form": {field: row[field] for field in fields if row[field]},
            **(
                {"annual_review": annual_views[row.id]}
                if row.id in annual_views
                else {}
            ),
        }
        for row in rows
    ]


def _task_progress(session, user, roster, allowed):
    owner = (
        Task.created_by == user.id
        if user.role == "manager"
        else True
        if user.role == "student"
        else Task.reviewer_id == user.id
    )
    eligible = (
        owner,
        select(Assignment.id)
        .where(
            Assignment.task_id == Task.id,
            Assignment.student_id.in_(_student_scope(user)),
        )
        .correlate(Task)
        .exists(),
    )
    total = session.scalar(select(func.count()).select_from(Task).where(*eligible))
    assignments = Assignment.task_id == Task.id, Assignment.student_id.in_(roster)
    required = (
        select(func.count())
        .select_from(Assignment)
        .where(*assignments)
        .correlate(Task)
        .scalar_subquery()
    )
    done = (
        select(func.count())
        .select_from(Submission)
        .join(
            Assignment,
            and_(
                Assignment.task_id == Submission.task_id,
                Assignment.student_id == Submission.student_id,
            ),
        )
        .where(*assignments, allowed, Submission.effective_archive_id.is_not(None))
        .correlate(Task)
        .scalar_subquery()
    )
    query = select(
        Task.id,
        Task.title,
        Task.period,
        Task.deadline,
        done.label("done"),
        required.label("total"),
    ).where(*eligible)
    if user.role == "student":
        query = query.join(Assignment).where(Assignment.student_id == user.id)
    preview = session.execute(query.limit(3)).mappings().all()
    return total, preview


def _reminders(session, user, roster):
    roster_ids = set(session.scalars(roster))
    automatic = [
        {key: warning[key] for key in ("id", "student", "title", "text")}
        | {"automatic": True}
        for warning in warnings_for(session, user)
        if warning["status"] in ("open", "tracking")
        and warning["student"] in roster_ids
    ]
    manual_scope = (FollowUp.student_id.in_(roster), FollowUp.status == "open")
    manual_count = session.scalar(
        select(func.count()).select_from(FollowUp).where(*manual_scope)
    )
    preview = automatic[:3]
    if len(preview) < 3:
        manual = session.execute(
            select(
                FollowUp.id,
                FollowUp.student_id.label("student"),
                FollowUp.title,
                FollowUp.text,
            )
            .where(*manual_scope)
            .order_by(FollowUp.updated_at.desc())
            .limit(3 - len(preview))
        ).mappings()
        preview.extend(dict(row) for row in manual)
    return len(automatic) + manual_count, preview


@router.get("/summary")
def summary(
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
):
    students = _student_scope(user)
    roster = select(User.id).where(User.id.in_(students), User.role == "student")
    allowed = _submission_scope(user, students)
    status_counts = {}
    archived = 0
    for status, count, effective in session.execute(
        select(
            Submission.status,
            func.count(),
            func.count(Submission.effective_archive_id),
        )
        .where(allowed)
        .group_by(Submission.status)
    ):
        status_counts[status] = count
        archived += effective
    annual_views = {}
    todo_allowed = and_(allowed, review_todo_scope(user))
    rows = current_review_rows(
        session,
        todo_allowed,
        annual.current_scope(),
        Submission.status.in_(("pending_review", "returned")),
    )
    for sub, version, review, job in rows:
        view = annual.projection(user, sub, version, review, job)
        if view and (
            user.role != "student"
            or view["can_supplement"]
            or view["state"] == "returned"
        ):
            annual_views[sub.id] = view
    if user.role == "student":
        todo_allowed = and_(
            allowed, or_(~annual.current_scope(), Submission.id.in_(annual_views))
        )
    todos = {
        key: {
            "count": session.scalar(
                select(func.count())
                .select_from(Submission)
                .where(todo_allowed, Submission.status.in_(statuses))
            ),
            "items": _preview(session, user, todo_allowed, statuses, annual_views),
        }
        for key, statuses in TODO_STATUSES.items()
    }
    task_count, task_preview = _task_progress(session, user, roster, allowed)
    reminder_count, reminders = _reminders(session, user, roster)
    preview_ids = {
        row["student_id"] for group in todos.values() for row in group["items"]
    }
    preview_ids.update(row["student"] for row in reminders)
    people = (
        session.execute(
            select(
                User.id,
                User.name,
                func.coalesce(StudentProfile.number, User.username).label("number"),
            )
            .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
            .where(
                User.id.in_(roster),
                User.id.in_(preview_ids),
            )
        )
        .mappings()
        .all()
    )
    return {
        "student_count": session.scalar(
            select(func.count()).select_from(roster.subquery())
        ),
        "status_counts": status_counts,
        "archived": archived,
        "todos": todos,
        "task_count": task_count,
        "tasks": task_preview,
        "reminder_count": reminder_count,
        "reminders": reminders,
        "students": people,
    }


@router.get("/duplicates")
def duplicates(
    submission_id: str,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
):
    record = get_sub(session, user, submission_id)
    identifier = func.coalesce(
        *(func.nullif(_form_value(user, field), "") for field in DEDUPE_FIELDS)
    )
    key = session.scalar(
        select(identifier)
        .select_from(Submission)
        .outerjoin(Version, _version_join())
        .where(
            Submission.id == submission_id,
        )
    )
    if not key:
        return []
    rows = session.execute(
        select(
            Submission.id,
            Submission.status,
            Submission.kind,
            *(_form_value(user, field).label(field) for field in TITLE_FIELDS),
        )
        .outerjoin(Version, _version_join())
        .where(
            _submission_scope(user, _student_scope(user)),
            Submission.id != submission_id,
            Submission.student_id == record.student_id,
            Submission.kind == record.kind,
            identifier == key,
        )
        .order_by(Submission.created_at.desc(), Submission.id)
    ).mappings()
    return [
        {
            "id": row.id,
            "status": row.status,
            "kind": row.kind,
            "form": {field: row[field] for field in TITLE_FIELDS if row[field]},
        }
        for row in rows
    ]
