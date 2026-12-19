"""Explicit teacher preferences and search over visible conversation history."""

from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from ..db import AgentPreference, User
from ..teacher_agent.contract import ConversationSummary


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verbosity: Literal["brief", "detailed"] | None = None
    presentation: Literal["text", "chart", "table"] | None = None


def _preference_row(session: Session, user_id: str) -> AgentPreference | None:
    from ..teacher_agent.conversation import ActorContext

    actor = ActorContext.from_user(session.get(User, user_id))
    return session.get(AgentPreference, (user_id, actor.role))


def load_preferences(session: Session, user_id: str) -> dict:
    row = _preference_row(session, user_id)
    if row is None:
        return {}
    return Preferences.model_validate(row.preferences).model_dump(exclude_none=True)


def read_preferences(engine, actor) -> Preferences:
    with engine.sessions() as session:
        return Preferences(**load_preferences(session, actor.user_id))


def save_preferences(engine, actor, body: Preferences) -> Preferences:
    values = body.model_dump(exclude_none=True)
    with engine.sessions.begin() as session:
        row = _preference_row(session, actor.user_id)
        if row is None:
            if values:
                session.add(AgentPreference(user_id=actor.user_id, role=session.get(User, actor.user_id).role,
                                            preferences=values))
        elif values:
            row.preferences = values
        else:
            session.delete(row)
    return body


def search_history(engine, actor, q: str) -> list[ConversationSummary]:
    query = q.strip().casefold()
    limit = 50
    matches = []
    offset = 0
    while True:
        page = engine.list_conversations(actor, limit=limit, offset=offset)
        for summary in page:
            if query not in summary.title.casefold():
                if not summary.turn_count:
                    continue
                detail = engine.get_conversation(actor, summary.id)
                if not any(
                    not turn.access_revoked and query in turn.user_message.casefold() for turn in detail.turns
                ):
                    continue
            matches.append(summary)
            if len(matches) == limit:
                return matches
        if len(page) < limit:
            return matches
        offset += limit
