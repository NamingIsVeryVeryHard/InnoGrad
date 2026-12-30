"""Shared storage for one active tool grant per conversation."""

import os
from collections.abc import Generator
from contextlib import contextmanager
from time import time

from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from typing_extensions import TypedDict

from ..db import AgentRun, TurnGrant, now
from .contract import (
    ConcurrencyConflictError,
    QuerySpec,
    ResourceNotFoundError,
    ResultEnvelope,
    TurnBudget,
)

_GRANT_ENDED = "本轮查询授权已结束"


class QueryCall(TypedDict):
    result: ResultEnvelope
    receipt: dict[str, object]


class ActiveTurnGrant(BaseModel):
    teacher_id: str
    conversation_id: str
    turn_id: str
    version: int
    scope_digest: str
    selected: list[str]
    budget: TurnBudget
    calls: list[QueryCall] = Field(default_factory=list)
    call_ids: list[str] = Field(default_factory=list)
    tool_failures: int = 0
    clarification_subjects: list[str] | None = None
    selection_query: QuerySpec | None = None
    role: str

    @property
    def query_count(self) -> int:
        return len(self.calls)


def _require_run(session: Session, row: TurnGrant, grant: ActiveTurnGrant) -> None:
    run = session.scalar(
        select(AgentRun.owner)
        .where(
            AgentRun.user_id == grant.teacher_id,
            AgentRun.conversation_id == row.conversation_id,
            AgentRun.key == row.run_key,
            AgentRun.scope_digest == grant.scope_digest,
            AgentRun.owner == row.owner,
            AgentRun.status == "running",
            AgentRun.lease_until > now(),
        )
        .with_for_update()
    )
    if run is None:
        raise ResourceNotFoundError(_GRANT_ENDED)


class TurnGrantStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def issue(self, key: str, grant: ActiveTurnGrant, run_key: str, owner: str) -> None:
        live = (
            select(AgentRun.key)
            .where(
                AgentRun.conversation_id == TurnGrant.conversation_id,
                AgentRun.key == TurnGrant.run_key,
                AgentRun.owner == TurnGrant.owner,
                AgentRun.status == "running",
                AgentRun.lease_until > now(),
            )
            .exists()
        )
        try:
            with self.sessions.begin() as session:
                session.execute(
                    delete(TurnGrant).where(
                        TurnGrant.conversation_id == grant.conversation_id,
                        ~live
                        | (TurnGrant.accepting & (TurnGrant.expires_at <= time())),
                    )
                )
                row = TurnGrant(
                    token_hash=key,
                    conversation_id=grant.conversation_id,
                    run_key=run_key,
                    owner=owner,
                    expires_at=time()
                    + int(os.getenv("TEACHER_AGENT_TIMEOUT_SECONDS", "120")),
                    accepting=True,
                    payload=grant.model_dump(mode="json", by_alias=True),
                )
                _require_run(session, row, grant)
                session.add(row)
        except IntegrityError:
            raise ConcurrencyConflictError("当前对话正在处理另一轮查询") from None

    @contextmanager
    def claim(
        self, key: str, *, finalize: bool = False
    ) -> Generator[tuple[Session, ActiveTurnGrant]]:
        with self.sessions.begin() as session:
            # UPDATE takes the writer lock before reading the payload on SQLite too.
            row = session.scalar(
                update(TurnGrant)
                .where(TurnGrant.token_hash == key, TurnGrant.accepting)
                .values(accepting=not finalize)
                .returning(TurnGrant)
            )
            if row is None or (not finalize and row.expires_at <= time()):
                raise ResourceNotFoundError(_GRANT_ENDED)
            grant = ActiveTurnGrant.model_validate(row.payload)
            _require_run(session, row, grant)
            yield session, grant
            if not finalize:
                row.payload = grant.model_dump(mode="json", by_alias=True)

    def finalize(self, key: str) -> ActiveTurnGrant:
        # Close callbacks before the caller starts a separate turn commit or revision.
        with self.claim(key, finalize=True) as (_, grant):
            return grant

    def revoke(self, key: str) -> None:
        with self.sessions.begin() as session:
            session.execute(delete(TurnGrant).where(TurnGrant.token_hash == key))
