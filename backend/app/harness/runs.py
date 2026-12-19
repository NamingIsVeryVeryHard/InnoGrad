from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.exc import IntegrityError

from ..access import supervised_students
from ..db import AgentRun, AIJob, QueryConversation, Submission, now, uid
from ..model_client.settings import RUNTIME_MODES
from .runtime import can_steer
from ..teacher_agent.contract import ConcurrencyConflictError

ACTIVE = ("waiting", "running", "stopping")


def _lease():
    return (datetime.now(timezone.utc) + timedelta(seconds=45)).isoformat()


def _add(row, status, tool=None, *, completed=None):
    row.status = status
    row.updated_at = now()
    row.lease_until = _lease() if status in ACTIVE else None
    seq = row.events[-1]["seq"] + 1 if row.events else 1
    event = {"status": status, "at": row.updated_at, "seq": seq}
    if tool:
        event["tool"] = tool
    if completed:
        event["step"], event["outcome"] = completed
    row.events = [*row.events, event]


def snapshot(row, index=None):
    events = row.events[:index]
    seq = events[-1]["seq"]
    steps = []
    for event in events:
        if event["status"] == "running" and "tool" not in event and "step" not in event:
            for step in steps:
                if step["status"] == "running":
                    step["status"] = "failed"
        if "tool" in event:
            steps.append({"tool": event["tool"], "status": "running"})
        if "step" in event:
            steps[event["step"]]["status"] = event["outcome"]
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


def recent(session, user_id, digest):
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


def recover(sessions, owners=()):
    with sessions.begin() as session:
        if owners:
            session.execute(update(AgentRun).where(
                AgentRun.owner.in_(owners), AgentRun.status.in_(ACTIVE),
            ).values(lease_until=_lease()))
        expired = select(AgentRun).where(AgentRun.status.in_(ACTIVE), AgentRun.lease_until <= now())
        for row in session.scalars(expired):
            session.expunge(row)
            _add(row, "interrupted")
            session.execute(update(AgentRun).where(
                AgentRun.user_id == row.user_id, AgentRun.conversation_id == row.conversation_id,
                AgentRun.key == row.key, AgentRun.revision == row.revision, AgentRun.lease_until <= now(),
            ).values(status=row.status, events=row.events, updated_at=row.updated_at,
                     lease_until=None, revision=AgentRun.revision + 1))


class RunJournal:
    def __init__(self, sessions, key, digest, runtime):
        self.sessions = sessions
        self.key = key
        self.owner = uid()
        self.can_steer = can_steer(runtime)
        try:
            with sessions.begin() as session:
                row = session.get(AgentRun, key)
                if row is None:
                    row = AgentRun(user_id=key[0], conversation_id=key[1], key=key[2], events=[])
                    session.add(row)
                elif row.status in (*ACTIVE, "finished"):
                    raise ConcurrencyConflictError("该请求正在执行或已完成")
                elif row.scope_digest != digest:
                    raise ConcurrencyConflictError("权限已变化，请重新提问")
                row.owner = self.owner
                row.runtime = runtime
                row.scope_digest = digest
                _add(row, "waiting")
                row.events = row.events[-1:]
        except (IntegrityError, StaleDataError):
            raise ConcurrencyConflictError("该请求正在执行") from None

    def append(self, session, status, tool=None, *, completed=None):
        row = session.get(AgentRun, self.key)
        if not row or row.owner != self.owner or row.status not in ACTIVE:
            raise ConcurrencyConflictError("本轮已结束")
        _add(row, status, tool, completed=completed)
        return row

    def publish(self, status, tool=None, *, completed=None):
        with self.sessions.begin() as session:
            self.append(session, status, tool, completed=completed)
