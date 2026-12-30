import os
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.exc import IntegrityError

from ..access import supervised_students
from ..db import AgentRun, AIJob, QueryConversation, Submission, now, uid
from ..model_client.settings import RUNTIME_MODES
from .contracts import PlannerConfigError, PlannerUnavailableError
from .runtime import can_steer
from ..teacher_agent.contract import ConcurrencyConflictError, IdempotencyConflictError, TeacherAgentError

RunKey = tuple[str, str, str]

ACTIVE = ("waiting", "running", "stopping")
WAITING = (
    AgentRun.status == "waiting",
    AgentRun.queued_session.is_not(None),
    AgentRun.lease_until.is_(None),
)
MAX_RECOVERIES = 3


class QueueFull(TeacherAgentError):
    status_code = 429
    code = "TURN_QUEUE_FULL"


class QueueTimeout(PlannerUnavailableError):
    code = "TURN_QUEUE_TIMEOUT"


def _lease() -> str:
    return (datetime.now(UTC) + timedelta(seconds=45)).isoformat()


def _add(row: AgentRun, status: str, tool: str | None = None, *, completed: tuple[int, str] | None = None) -> None:
    row.status = status
    row.updated_at = now()
    row.lease_until = _lease() if status in ACTIVE else None
    if status not in ACTIVE:
        row.queued_session = row.request = row.preview = row.steering = None
        row.queue_deadline = None
    seq = int(row.events[-1]["seq"]) + 1 if row.events else 1
    event: dict[str, str | int] = {"status": status, "at": row.updated_at, "seq": seq}
    if tool:
        event["tool"] = tool
    if completed:
        event["step"], event["outcome"] = completed
    row.events = [*row.events, event]


def snapshot(row: AgentRun, index: int | None = None) -> dict[str, object]:
    events = row.events[:index]
    seq = events[-1]["seq"]
    steps: list[dict[str, str]] = []
    for event in events:
        if event["status"] == "running" and "tool" not in event and "step" not in event:
            for step in steps:
                if step["status"] == "running":
                    step["status"] = "failed"
        if "tool" in event:
            steps.append({"tool": str(event["tool"]), "status": "running"})
        if "step" in event:
            steps[int(event["step"])]["status"] = str(event["outcome"])
    if events[-1]["status"] not in ACTIVE:
        for step in steps:
            if step["status"] == "running":
                step["status"] = "completed" if events[-1]["status"] == "finished" else "failed"
    return {
        "conversation_id": row.conversation_id, "key": row.key, "seq": seq,
        "status": events[-1]["status"], "updated_at": events[-1]["at"],
        "tools": [step["tool"] for step in steps], "steps": steps,
        "runtime": row.runtime, "can_steer": can_steer(row.runtime),
    }


def recent(session: Session, user_id: str, digest: str) -> list[dict[str, object]]:
    rows = session.scalars(select(AgentRun).join(QueryConversation).where(
        AgentRun.user_id == user_id, AgentRun.scope_digest == digest,
        QueryConversation.teacher_id == user_id, QueryConversation.status == "active",
    ).order_by(AgentRun.updated_at.desc()).limit(20))
    return [snapshot(row) for row in rows]


def review_counts(session, user):
    counts = session.execute(
        select(AIJob.status, func.count()).join(Submission, Submission.current_version_id == AIJob.version_id)
        .where(Submission.reviewer_id == user.id, Submission.student_id.in_(supervised_students(user)),
               Submission.kind != "annual", AIJob.config["mode"].as_string().in_(RUNTIME_MODES))
        .group_by(AIJob.status)
    )
    return dict(counts.all())


def _lock_queue(session: Session) -> None:
    # Serialize additions, including lease recovery, even when the queue is empty.
    connection = session.connection()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    elif connection.dialect.name == "postgresql":
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(77, 3)")


def _queue_deadline() -> str:
    try:
        timeout = int(os.getenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "5"))
        if timeout < 0:
            raise ValueError
        return (datetime.now(UTC) + timedelta(seconds=timeout)).isoformat()
    except (ValueError, OverflowError):
        raise PlannerConfigError("规划服务排队配置无效") from None


def _expire_waiting(session: Session) -> None:
    expired = select(AgentRun).where(
        *WAITING, AgentRun.queue_deadline.is_(None) | (AgentRun.queue_deadline <= now()),
    ).with_for_update()
    for row in session.scalars(expired):
        if row.queue_deadline is None:
            # Pre-migration requests get their first deadline when service resumes.
            row.queue_deadline = _queue_deadline()
            continue
        _add(row, "failed")
        row.events[-1]["reason"] = QueueTimeout.code


def _admit(session: Session, user_id: str) -> str:
    try:
        total = int(os.getenv("TEACHER_AGENT_MAX_QUEUED", "32"))
        per_user = int(os.getenv("TEACHER_AGENT_MAX_QUEUED_PER_USER", "4"))
        if total < 1 or per_user < 1:
            raise ValueError
    except ValueError:
        raise PlannerConfigError("规划服务排队配置无效") from None
    waiting, owned = session.execute(select(
        func.count(), func.count().filter(AgentRun.user_id == user_id),
    ).select_from(AgentRun).where(*WAITING)).one()
    if waiting >= total or owned >= per_user:
        raise QueueFull("任务队列已满，请稍后重试", retry_after_seconds=1)
    deadline = _queue_deadline()
    if deadline <= now():
        raise QueueTimeout("任务排队超时，请重试", retry_after_seconds=1)
    return deadline


def pending(sessions: sessionmaker[Session], key: RunKey) -> Literal["queued", "running"] | None:
    with sessions() as session:
        state = session.execute(select(AgentRun.lease_until, AgentRun.queue_deadline).where(
            AgentRun.user_id == key[0], AgentRun.conversation_id == key[1],
            AgentRun.key == key[2], AgentRun.status.in_(ACTIVE),
        )).one_or_none()
        if state is None:
            return None
        if state.lease_until:
            return "running"
        if state.queue_deadline and state.queue_deadline > now():
            return "queued"
    with sessions.begin() as session:
        _lock_queue(session)
        _expire_waiting(session)
    return None


def recover(sessions: sessionmaker[Session], owners: tuple[str, ...] | list[str] = ()) -> None:
    with sessions.begin() as session:
        _lock_queue(session)
        _expire_waiting(session)
        if owners:
            session.execute(update(AgentRun).where(
                AgentRun.owner.in_(owners), AgentRun.status.in_(ACTIVE), AgentRun.lease_until > now(),
            ).values(lease_until=_lease()))
        expired = select(AgentRun).where(
            AgentRun.status.in_(ACTIVE), AgentRun.lease_until <= now(),
        ).with_for_update()
        for row in session.scalars(expired):
            row.owner = uid()
            if row.status == "stopping" or row.request is None:
                _add(row, "cancelled" if row.status == "stopping" else "interrupted")
                continue
            if row.recovery_count >= MAX_RECOVERIES:
                _add(row, "failed")
                row.events[-1]["reason"] = "RECOVERY_LIMIT"
                continue
            try:
                row.queue_deadline = _admit(session, row.user_id)
            except (QueueFull, QueueTimeout) as error:
                _add(row, "failed")
                row.events[-1]["reason"] = error.code
                continue
            row.recovery_count += 1
            _add(row, "waiting")
            row.events = row.events[-1:]
            row.preview = row.lease_until = None


class RunJournal:
    def __init__(self, sessions: sessionmaker[Session], key: RunKey, digest: str, runtime: str,
                 *, claimed: AgentRun | None = None, request: dict[str, object] | None = None) -> None:
        self.sessions = sessions
        self.key = key
        self.owner = claimed.owner if claimed else uid()
        self.claimed = claimed
        self.steering = list(claimed.steering or []) if claimed else []
        self.can_steer = bool(can_steer(runtime))
        if claimed:
            if (claimed.user_id, claimed.conversation_id, claimed.key) != key or claimed.scope_digest != digest or claimed.runtime != runtime:
                raise ConcurrencyConflictError("执行配置或权限已变化，请重新提问")
            return
        try:
            with sessions.begin() as session:
                if request is not None:
                    _lock_queue(session)
                    _expire_waiting(session)
                row = session.get(AgentRun, key)
                if row and row.scope_digest != digest:
                    raise ConcurrencyConflictError("权限已变化，请重新提问")
                if request is not None and row and row.status in ACTIVE:
                    if not row.request or row.request["body"] != request["body"]:
                        raise IdempotencyConflictError("幂等键已用于其他内容")
                    return
                if request is not None and row and row.status == "finished":
                    return
                deadline = _admit(session, key[0]) if request is not None else None
                if row is None:
                    row = AgentRun(user_id=key[0], conversation_id=key[1], key=key[2], events=[])
                    session.add(row)
                elif row.status in (*ACTIVE, "finished"):
                    raise ConcurrencyConflictError("该请求正在执行或已完成")
                row.owner = self.owner
                row.recovery_count = 0
                row.runtime = runtime
                row.scope_digest = digest
                _add(row, "waiting")
                row.events = row.events[-1:]
                if request is not None:
                    row.queue_deadline = deadline
                    row.queued_session = row.conversation_id
                    row.request = request
                    row.lease_until = None
        except (IntegrityError, StaleDataError):
            raise ConcurrencyConflictError("该请求正在执行") from None

    def append(self, session: Session, status: str, tool: str | None = None, *,
               completed: tuple[int, str] | None = None) -> AgentRun:
        row = session.get(AgentRun, self.key)
        if (not row or row.owner != self.owner or row.status not in ACTIVE
                or not row.lease_until or row.lease_until <= now()):
            raise ConcurrencyConflictError("本轮已结束")
        if row.status == "stopping" and status != "cancelled":
            raise ConcurrencyConflictError("本轮已停止")
        if status == "finished" and self.claimed and self.steering != (row.steering or []):
            raise ConcurrencyConflictError("追加指令尚未送达，请重试")
        _add(row, status, tool, completed=completed)
        return row

    def publish(self, status: str, tool: str | None = None, *,
                completed: tuple[int, str] | None = None) -> None:
        with self.sessions.begin() as session:
            self.append(session, status, tool, completed=completed)

def claim(sessions: sessionmaker[Session]) -> AgentRun | None:
    available = (
        *WAITING,
        AgentRun.queue_deadline.is_(None) | (AgentRun.queue_deadline > now()),
    )
    next_session = (
        select(AgentRun.queued_session)
        .where(*available)
        .order_by(AgentRun.updated_at, AgentRun.queued_session)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    with sessions.begin() as session:
        return session.scalar(
            update(AgentRun)
            .where(*available, AgentRun.queued_session == next_session)
            .values(owner=uid(), lease_until=_lease(), queue_deadline=None, revision=AgentRun.revision + 1)
            .returning(AgentRun)
        )


def remote_control(sessions: sessionmaker[Session], key: RunKey, action: str | None,
                   message: str | None) -> dict[str, object]:
    try:
        with sessions.begin() as session:
            row = session.get(AgentRun, key, with_for_update=bool(action))
            if not row or not row.request or row.status not in ("waiting", "running"):
                if action:
                    raise ConcurrencyConflictError("本轮未启动或已经结束")
                return {"status": "finished", "tools": [], "steering": []}
            if action == "stop":
                _add(row, "cancelled")
            elif action == "steer" and message:
                if not can_steer(row.runtime) or row.status != "running":
                    raise ConcurrencyConflictError("本轮暂时无法追加指令")
                messages = [*(row.steering or []), message]
                if len(messages) > 8 or int(str(row.request["length"])) + sum(len(m)+1 for m in messages) > 2000:
                    raise TeacherAgentError("本轮追加内容已达上限，请在下一轮继续")
                row.steering = messages
            return {"status": row.status, "tools": snapshot(row)["tools"], "steering": row.steering or []}
    except StaleDataError:
        raise ConcurrencyConflictError("本轮状态已变化，请重试") from None
