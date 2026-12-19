"""Teacher query scope, ownership, execution, and run recording."""

import hashlib
import json
from typing import TypeVar, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import scope_ids
from ..db import Audit, QueryConversation, QueryRun, User, now, uid
from .contract import UNSUPPORTED_DOMAIN_MESSAGE, ClarificationPrompt, QuerySpec, ResourceNotFoundError, ResultEnvelope
from .queries import materialize


QueryScope = tuple[set[str], str]
_Record = TypeVar("_Record", QueryConversation, QueryRun)


def query_scope(session: Session, user: User) -> QueryScope:
    ids = set(cast(list[str], scope_ids(session, user)))
    digest = hashlib.sha256(json.dumps(sorted(ids)).encode()).hexdigest()
    return ids, digest


def owned_record(session: Session, user: User, model: type[_Record], ident: str) -> _Record:
    obj = session.scalar(select(model).where(model.id == ident, model.teacher_id == user.id))
    if obj is None:
        raise ResourceNotFoundError("记录不存在或无权访问")
    return obj


def query_notice(status):
    text = (UNSUPPORTED_DOMAIN_MESSAGE if status == "unsupported_domain"
            else "请明确查询范围或选择学生。")
    return ResultEnvelope(status=status, clarification=ClarificationPrompt(message=text))


def record_run(
    session: Session, user: User, spec: QuerySpec, scope: QueryScope, *,
    conversation_id: str | None = None, turn_id: str | None = None,
    parent_run_id: str | None = None, run_id: str | None = None,
) -> ResultEnvelope:
    if parent_run_id:
        owned_record(session, user, QueryRun, parent_run_id)
    ident, stamp = run_id or uid(), now()
    result = materialize(session, user, spec, run_id=ident, data_as_of=stamp)
    if result.status != "ok":
        return result.model_copy(update={"turn_id": turn_id, "conversation_id": conversation_id, "applied_query": None})
    return save_result(session, user, scope, result, conversation_id=conversation_id, turn_id=turn_id,
                       parent_run_id=parent_run_id)


def save_result(
    session: Session, user: User, scope: QueryScope, result: ResultEnvelope, *,
    conversation_id: str | None, turn_id: str | None, parent_run_id: str | None = None,
) -> ResultEnvelope:
    spec = result.applied_query
    ident = result.query_run_id
    summary = result.summary
    assert spec is not None and summary is not None
    stamp = summary.data_as_of
    result = result.model_copy(update={"conversation_id": conversation_id, "turn_id": turn_id})
    session.add(QueryRun(id=ident, conversation_id=conversation_id, turn_id=turn_id,
                         parent_run_id=parent_run_id, teacher_id=user.id, domain=spec.domain,
                         operation=spec.operation, basis=spec.basis, applied_query=spec.model_dump(mode="json", by_alias=True),
                         scope_digest=scope[1], scope_size=len(scope[0]), data_as_of=stamp,
                         result_version=result.schema_version, created_at=stamp,
                         result=result.model_dump(mode="json", by_alias=True),
                         metric_receipt={card.key: card.value for card in summary.metrics},
                         source_refs=[{"version_id": source.version_id} for source in result.sources]))
    session.add(Audit(actor_id=user.id, action="teacher_agent.query", object_id=ident))
    return result
