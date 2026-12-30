from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import os
from sqlalchemy import (
    Engine,
    create_engine,
    event,
    String,
    Text,
    Integer,
    ForeignKey,
    Float,
    Index,
    text,
    UniqueConstraint,
    JSON,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def uid():
    return str(uuid4())


def now():
    return datetime.now(timezone.utc).isoformat()


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(30))
    password_hash: Mapped[str] = mapped_column(Text)
    enabled: Mapped[int] = mapped_column(Integer, default=1)


class LoginSession(Base):
    __tablename__ = "login_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    csrf: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[str] = mapped_column(String(40))
    last_activity_at: Mapped[str] = mapped_column(String(40))


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    username_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    failure_count: Mapped[int] = mapped_column(Integer)
    locked_until: Mapped[str | None] = mapped_column(String(40))


class Supervision(Base):
    __tablename__ = "supervisions"
    __table_args__ = (UniqueConstraint("student_id", "teacher_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    teacher_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    valid_from: Mapped[str] = mapped_column(String(40))
    valid_to: Mapped[str | None] = mapped_column(String(40), nullable=True)


class Task(Base):
    __tablename__ = "cultivation_tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(200))
    period: Mapped[str] = mapped_column(String(80))
    deadline: Mapped[str] = mapped_column(String(40))
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    requirements: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    publication_status: Mapped[str] = mapped_column(String(24), server_default="draft")
    review_deadline: Mapped[str | None] = mapped_column(String(40))
    published_at: Mapped[str | None] = mapped_column(String(40))
    publish_note: Mapped[str | None] = mapped_column(Text)

    @property
    def assessment_status(self) -> str:
        if (
            self.publication_status in ("draft", "reviewing")
            and self.review_deadline
            and now() >= self.review_deadline
        ):
            return "ready_to_publish"
        return self.publication_status


class Assignment(Base):
    __tablename__ = "task_assignments"
    __table_args__ = (UniqueConstraint("task_id", "student_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(ForeignKey("cultivation_tasks.id"))
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (UniqueConstraint("task_id", "student_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(30))
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("cultivation_tasks.id"), nullable=True
    )
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(30), default="draft")
    draft: Mapped[dict] = mapped_column(JSON, default=dict)
    lock_version: Mapped[int] = mapped_column(Integer, default=0)
    current_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    effective_archive_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class Version(Base):
    __tablename__ = "submission_versions"
    __table_args__ = (UniqueConstraint("submission_id", "number"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    number: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class File(Base):
    __tablename__ = "files"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(100))
    storage_key: Mapped[str] = mapped_column(String(36), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="ready")


class AttachmentAnalysis(Base):
    __tablename__ = "attachment_analyses"
    file_id: Mapped[str] = mapped_column(ForeignKey("files.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    lease_until: Mapped[str | None] = mapped_column(String(40))
    use_agent: Mapped[bool] = mapped_column(default=False)
    blocks: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    candidates: Mapped[list[dict[str, object]]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text)


class Decision(Base):
    __tablename__ = "review_decisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(
        ForeignKey("submission_versions.id"), unique=True
    )
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    actor_type: Mapped[str] = mapped_column(
        String(20), default="human", server_default="human"
    )
    ai_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("ai_jobs.id"), nullable=True
    )
    outcome: Mapped[str] = mapped_column(String(30))
    opinion: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class Archive(Base):
    __tablename__ = "archives"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(
        ForeignKey("submission_versions.id"), unique=True
    )
    decision_id: Mapped[str] = mapped_column(
        ForeignKey("review_decisions.id"), unique=True
    )
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class AssessmentReview(Base):
    __tablename__ = "assessment_reviews"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(ForeignKey("submission_versions.id"), unique=True)
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    conclusion: Mapped[str] = mapped_column(String(30))
    published_rank: Mapped[int | None] = mapped_column(Integer)
    result: Mapped[dict] = mapped_column(JSON)
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class AssessmentAppeal(Base):
    __tablename__ = "assessment_appeals"
    __table_args__ = (
        Index("ix_assessment_appeals_version_created", "version_id", "created_at"),
        Index("ix_assessment_appeals_submission_created", "submission_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    version_id: Mapped[str] = mapped_column(ForeignKey("submission_versions.id"))
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    response: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    original_result: Mapped[dict[str, object]] = mapped_column(JSON)
    updated_result: Mapped[dict[str, object] | None] = mapped_column(
        JSON, nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    resolved_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class Idempotency(Base):
    __tablename__ = "idempotency"
    __table_args__ = (UniqueConstraint("user_id", "operation", "key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    operation: Mapped[str] = mapped_column(String(200))
    key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict[str, object]] = mapped_column(JSON)


class Outbox(Base):
    __tablename__ = "outbox_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(100))
    aggregate_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class Audit(Base):
    __tablename__ = "audit_logs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(100))
    object_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    result: Mapped[str | None] = mapped_column(String(20))


def connect(url: str | None = None) -> tuple[Engine, sessionmaker[Session]]:
    Path("runtime").mkdir(exist_ok=True)
    url = url or os.getenv("DATABASE_URL", "sqlite:///runtime/development.db")
    if url.startswith("postgresql"):
        size = int(os.getenv("DB_POOL_SIZE", "12"))
        overflow = int(os.getenv("DB_MAX_OVERFLOW", "3"))
        if size < 1 or overflow < 0:
            raise ValueError(
                "DB_POOL_SIZE must be positive and DB_MAX_OVERFLOW non-negative"
            )
        engine = create_engine(
            url, pool_size=size, max_overflow=overflow, pool_timeout=5
        )
    elif url.startswith("sqlite"):
        engine = create_engine(
            url, connect_args={"check_same_thread": False, "timeout": 20}
        )

        @event.listens_for(engine, "connect")
        def sqlite_setup(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

    else:
        engine = create_engine(url)

    return engine, sessionmaker(engine, expire_on_commit=False)


class Correction(Base):
    __tablename__ = "corrections"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    archive_id: Mapped[str] = mapped_column(ForeignKey("archives.id"))
    requested_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    opinion: Mapped[str | None] = mapped_column(Text, nullable=True)
    handled_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class ExportJob(Base):
    __tablename__ = "export_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    requested_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    manifest: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), default="queued")
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    expires_at: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class AIJob(Base):
    __tablename__ = "ai_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    version_id: Mapped[str] = mapped_column(ForeignKey("submission_versions.id"))
    requested_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    input_pack: Mapped[dict] = mapped_column(JSON)
    input_hash: Mapped[str] = mapped_column(String(64))
    config: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    execution_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_until: Mapped[str | None] = mapped_column(String(40), nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    finished_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class AnnualReview(Base):
    __tablename__ = "annual_reviews"
    version_id: Mapped[str] = mapped_column(
        ForeignKey("submission_versions.id"), primary_key=True
    )
    job_id: Mapped[str] = mapped_column(ForeignKey("ai_jobs.id"))
    issues: Mapped[list] = mapped_column(JSON, default=list)
    disputed: Mapped[bool] = mapped_column(default=False)


class ReviewChange(Base):
    __tablename__ = "review_changes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    reviewer_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class ReviewNotification(Base):
    __tablename__ = "review_notifications"
    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "outcome",
            name="uq_review_notifications_version_outcome",
        ),
        Index("ix_review_notifications_user_created", "user_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    submission_id: Mapped[str] = mapped_column(ForeignKey("submissions.id"))
    version_id: Mapped[str] = mapped_column(ForeignKey("submission_versions.id"))
    outcome: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    read_at: Mapped[str | None] = mapped_column(String(40), nullable=True)


class PortraitSnapshot(Base):
    __tablename__ = "portrait_snapshots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    archive_id: Mapped[str] = mapped_column(ForeignKey("archives.id"), unique=True)
    rule_version: Mapped[str] = mapped_column(String(80))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class StudentProfile(Base):
    __tablename__ = "student_profiles"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    number: Mapped[str] = mapped_column(String(100), unique=True)
    year: Mapped[str] = mapped_column(String(30))
    degree: Mapped[str] = mapped_column(
        String(20), default="未标注", server_default="未标注"
    )
    major: Mapped[str] = mapped_column(String(100))
    direction: Mapped[str] = mapped_column(String(200))
    stage: Mapped[str] = mapped_column(String(60), default="课程学习")


class RuleTemplate(Base):
    __tablename__ = "rule_templates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    requirements: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class StudentImport(Base):
    __tablename__ = "student_imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    rows: Mapped[list] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), default="preview")
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class FollowUp(Base):
    __tablename__ = "follow_ups"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("cultivation_tasks.id"), nullable=True
    )
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="open")
    lock_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    updated_at: Mapped[str] = mapped_column(String(40), default=now)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    last_seen: Mapped[str] = mapped_column(String(40))


class GrowthEntry(Base):
    __tablename__ = "growth_entries"
    plan_id: Mapped[str | None] = mapped_column(
        ForeignKey("growth_entries.id"), nullable=True
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    period: Mapped[str] = mapped_column(String(80))
    dimension: Mapped[str | None] = mapped_column(String(30), nullable=True)
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="planned")
    source_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("submission_versions.id"), nullable=True
    )
    source_field: Mapped[str | None] = mapped_column(String(100), nullable=True)
    source_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    lock_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    updated_at: Mapped[str] = mapped_column(String(40), default=now)


class WarningAction(Base):
    __tablename__ = "warning_actions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    warning_key: Mapped[str] = mapped_column(String(64), index=True)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(30))
    note: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40), default=now)


class QueryConversation(Base):
    __tablename__ = "query_conversation"
    __table_args__ = (Index("ix_query_conversation_teacher_updated", "teacher_id", "updated_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    teacher_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(200), default="新对话", server_default="新对话")
    active_domain: Mapped[str] = mapped_column(String(30), default="paper", server_default="paper")
    active_query_spec: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    turns_json: Mapped[list[dict]] = mapped_column(JSON(none_as_null=True), default=list, server_default=text("'[]'"))
    status: Mapped[str] = mapped_column(String(30), default="active", server_default="active")
    scope_digest_snapshot: Mapped[str] = mapped_column(String(64))
    scope_size_snapshot: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    turn_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lock_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[str] = mapped_column(String(40), default=now)
    updated_at: Mapped[str] = mapped_column(String(40), default=now)


class AgentPreference(Base):
    __tablename__ = "agent_preference"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(30), primary_key=True)
    preferences: Mapped[dict] = mapped_column(JSON)


class TurnGrant(Base):
    __tablename__ = "turn_grant"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("query_conversation.id"), unique=True)
    run_key: Mapped[str] = mapped_column(String(100))
    owner: Mapped[str] = mapped_column(String(36))
    expires_at: Mapped[float] = mapped_column(Float)
    accepting: Mapped[bool]
    payload: Mapped[dict[str, object]] = mapped_column(JSON)


class AgentRun(Base):
    __tablename__ = "agent_run"
    __table_args__ = (
        Index("ix_agent_run_owner_updated", "user_id", "updated_at"),
        Index("ix_agent_run_waiting", "status", "lease_until", "updated_at"),
    )

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("query_conversation.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    runtime: Mapped[str] = mapped_column(String(20))
    scope_digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20))
    owner: Mapped[str] = mapped_column(String(36))
    lease_until: Mapped[str | None] = mapped_column(String(40), index=True)
    queued_session: Mapped[str | None] = mapped_column(String(36), unique=True, index=True)
    queue_deadline: Mapped[str | None] = mapped_column(String(40))
    recovery_count: Mapped[int] = mapped_column(Integer, server_default="0")
    request: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True))
    steering: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    preview: Mapped[dict[str, object] | None] = mapped_column(JSON(none_as_null=True))
    revision: Mapped[int] = mapped_column(Integer)
    __mapper_args__ = {"version_id_col": revision}
    events: Mapped[list[dict[str, str | int]]] = mapped_column(JSON)
    updated_at: Mapped[str] = mapped_column(String(40), default=now)


class QueryRun(Base):
    __tablename__ = "query_run"
    __table_args__ = (
        Index("ix_query_run_teacher_created", "teacher_id", "created_at"),
        Index("ix_query_run_turn_id", "turn_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("query_conversation.id"))
    turn_id: Mapped[str | None] = mapped_column(String(36))
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("query_run.id"))
    teacher_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    domain: Mapped[str] = mapped_column(String(30))
    operation: Mapped[str] = mapped_column(String(30))
    basis: Mapped[str] = mapped_column(String(40))
    applied_query: Mapped[dict] = mapped_column(JSON)
    scope_digest: Mapped[str] = mapped_column(String(64))
    scope_size: Mapped[int] = mapped_column(Integer)
    data_as_of: Mapped[str] = mapped_column(String(40))
    result_version: Mapped[str] = mapped_column(String(40))
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), deferred=True)
    metric_receipt: Mapped[dict[str, int]] = mapped_column(JSON)
    source_refs: Mapped[list[dict[str, str | None]]] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40), default=now)
