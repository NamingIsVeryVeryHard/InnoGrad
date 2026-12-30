"""Execute queued teacher turns in a separate, lease-aware process."""

from __future__ import annotations

import logging
import os
import signal
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Event
from time import monotonic

from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from ..db import AgentRun, WorkerHeartbeat, connect, now
from ..model_client import settings
from ..teacher_agent.contract import ConcurrencyConflictError, TurnRequest
from ..teacher_agent.conversation import ActorContext, TeacherQueryEngine
from ..teacher_agent.turn_control import TurnCancelled
from .runs import ACTIVE, RunJournal, claim, recover

logger = logging.getLogger(__name__)


def execute(engine: TeacherQueryEngine, row: AgentRun) -> None:
    """Run one claimed turn and settle failures only while its lease is owned."""
    try:
        request = row.request
        if request is None:
            raise ValueError("Invalid queued turn request")
        role = request.get("role")
        body_data = request.get("body")
        if not isinstance(body_data, dict) or not isinstance(role, str):
            raise TypeError("Invalid queued turn request")
        actor = ActorContext(row.user_id, role)
        body = TurnRequest.model_validate(body_data)
        engine.submit_turn(
            actor, row.conversation_id, body, idempotency_key=row.key, claimed=row
        )
    except Exception as exc:
        if not isinstance(exc, TurnCancelled):
            logger.exception("Queued turn failed")
        try:
            with engine.sessions() as session:
                current = session.get(
                    AgentRun, (row.user_id, row.conversation_id, row.key)
                )
                stopping = current is not None and current.status == "stopping"
            journal = RunJournal(
                engine.sessions,
                (row.user_id, row.conversation_id, row.key),
                row.scope_digest,
                row.runtime,
                claimed=row,
            )
            journal.publish(
                "cancelled" if stopping or isinstance(exc, TurnCancelled) else "failed"
            )
        except (ConcurrencyConflictError, SQLAlchemyError):
            logger.info(
                "Could not settle turn; its lease or ownership may have changed",
                exc_info=True,
            )


def update_previews(
    sessions: sessionmaker[Session], engine: TeacherQueryEngine, rows: list[AgentRun]
) -> None:
    for row in rows:
        key = (row.user_id, row.conversation_id, row.key)
        preview = engine.active_turns.preview(key, row.owner)
        if preview is not None and row.preview != preview:
            with sessions.begin() as session:
                session.execute(
                    update(AgentRun)
                    .where(
                        AgentRun.user_id == row.user_id,
                        AgentRun.conversation_id == row.conversation_id,
                        AgentRun.key == row.key,
                        AgentRun.owner == row.owner,
                        AgentRun.status.in_(ACTIVE),
                        AgentRun.lease_until > now(),
                    )
                    .values(preview=preview)
                )
            row.preview = preview


def run(
    sessions: sessionmaker[Session],
    engine: TeacherQueryEngine,
    stop: Event,
    *,
    concurrency: int = 4,
    interval: float = 0.1,
) -> None:
    if concurrency < 1 or interval <= 0:
        raise ValueError("concurrency and interval must be positive")
    pending: dict[Future[None], AgentRun] = {}
    next_heartbeat = 0.0
    fast_until = 0.0
    with ThreadPoolExecutor(
        max_workers=concurrency, thread_name_prefix="harness"
    ) as pool:
        while pending or not stop.is_set():
            try:
                for future in list(pending):
                    if future.done():
                        del pending[future]
                        future.result()
                        fast_until = monotonic() + 0.2
                if monotonic() >= next_heartbeat:
                    recover(sessions, [row.owner for row in pending.values()])
                    with sessions.begin() as session:
                        session.merge(WorkerHeartbeat(id="harness", last_seen=now()))
                    next_heartbeat = monotonic() + 10
                update_previews(sessions, engine, list(pending.values()))
                while len(pending) < concurrency and not stop.is_set():
                    row = claim(sessions)
                    if row is None:
                        break
                    pending[pool.submit(execute, engine, row)] = row
            except SQLAlchemyError:
                logger.exception("Harness runner database operation failed")
            # A new turn often arrives just after the API returns the previous one.
            delay = min(interval, 0.02) if monotonic() < fast_until else interval
            if pending:
                wait(pending, timeout=delay, return_when=FIRST_COMPLETED)
            else:
                stop.wait(delay)


def main() -> None:
    settings.load_model_settings()
    logging.basicConfig(level=logging.INFO)
    database, sessions = connect()
    engine = TeacherQueryEngine(
        sessions,
        session_root=Path(os.getenv("FILE_ROOT", "runtime/files")).resolve()
        / ".agent-sessions",
    )
    stop = Event()

    def shutdown(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        run(
            sessions,
            engine,
            stop,
            concurrency=int(os.getenv("TEACHER_AGENT_MAX_CONCURRENCY", "4")),
        )
    finally:
        if close := getattr(engine.planner, "close", None):
            close()
        database.dispose()


if __name__ == "__main__":
    main()
