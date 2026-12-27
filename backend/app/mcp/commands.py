"""A single transactional boundary for tool writes, replays and human decisions."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import JSON, ForeignKey, String, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Audit, Base, Idempotency, now, uid
from ..intake.jobs import visible_job
from ..teacher_agent.query_runs import query_scope
from .contracts import ALL, Arguments, Context, Tool, tool
from .grants import scope_version


class Confirmation(Base):
    __tablename__ = "mcp_confirmations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    client_id: Mapped[str] = mapped_column(String(128))
    tool_name: Mapped[str] = mapped_column(String(128))
    arguments: Mapped[dict[str, object]] = mapped_column(JSON)
    scope_digest: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(32), default="confirmation_required")
    result: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)


class ConfirmationId(Arguments):
    confirmation_id: str = Field(min_length=1, max_length=36)


class Decision(Arguments):
    decision: Literal["approve", "decline"]


def _digest(data: object) -> str:
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _scope(ctx: Context, tool_name: str) -> str:
    consent = (
        scope_version(ctx)
        if tool_name in {"save_delegated_draft", "submit_delegated_for_review"}
        else None
    )
    return _digest([ctx.user.role, query_scope(ctx.session, ctx.user)[1], consent])


def owned(ctx: Context, identifier: str) -> Confirmation:
    row = ctx.session.get(Confirmation, identifier)
    if (
        row is None
        or row.user_id != ctx.user.id
        or row.scope_digest != _scope(ctx, row.tool_name)
    ):
        raise HTTPException(404, "确认记录不可用")
    return row


def summary(row: Confirmation) -> dict[str, object]:
    status = row.status
    if status == "confirmation_required" and row.expires_at <= now():
        status = "expired"
    return {
        "confirmation_id": row.id,
        "tool": row.tool_name,
        "client_id": row.client_id,
        "status": status,
        "expires_at": row.expires_at,
        "result": row.result,
    }


def _status(ctx: Context, args: ConfirmationId) -> object:
    return summary(owned(ctx, args.confirmation_id))


STATUS = tool(
    "get_confirmation",
    "查询本人需要确认的业务操作和最终回执。",
    ALL,
    ConfirmationId,
    _status,
)


def _prepare(ctx: Context, spec: Tool, args: dict[str, object], scope: str) -> object:
    if spec.inputs:
        spec.inputs.model_validate(args)
    row = Confirmation(
        id=uid(),
        user_id=ctx.user.id,
        client_id=ctx.client_id,
        tool_name=spec.name,
        arguments=args,
        scope_digest=scope,
        status="confirmation_required",
        expires_at=(datetime.now(UTC) + timedelta(minutes=15)).isoformat(),
    )
    ctx.session.add(row)
    return {**summary(row), "confirmation_url": f"{ctx.base_url}/mcp/confirm/{row.id}"}


def decide(ctx: Context, row: Confirmation, spec: Tool, decision: Decision) -> object:
    if (
        not spec.confirm
        or spec.name != row.tool_name
        or ctx.user.role not in spec.roles
    ):
        raise HTTPException(403, "当前操作不可用")
    if row.status != "confirmation_required":
        return summary(row)
    status = "approved" if decision.decision == "approve" else "declined"
    changed = ctx.session.scalar(
        update(Confirmation)
        .where(
            Confirmation.id == row.id,
            Confirmation.status == "confirmation_required",
            Confirmation.expires_at > now(),
        )
        .values(status=status)
        .returning(Confirmation.id)
    )
    if changed is None:
        ctx.session.refresh(row)
        return summary(row)
    if status == "approved":
        output = spec.execute(ctx, row.arguments)
        row.result = {"receipt_id": row.id, "data": jsonable_encoder(output)}
        row.scope_digest = _scope(ctx, row.tool_name)
    ctx.session.add(
        Audit(actor_id=ctx.user.id, action="mcp." + status, object_id=row.id)
    )
    return summary(row)


def execute(ctx: Context, spec: Tool, arguments: dict[str, object]) -> object:
    if not spec.write:
        return jsonable_encoder(spec.execute(ctx, arguments))
    args = arguments.copy()
    key = args.pop("idempotency_key", None)
    if not isinstance(key, str) or not key.strip() or len(key) > 100:
        raise HTTPException(
            422, "每次新操作请提供唯一 idempotency_key，重试时沿用原键。"
        )
    operation = "mcp/" + spec.name
    digest = _digest(args)
    scope = _scope(ctx, spec.name)
    session = ctx.session
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    # Claim before executing. A competing transaction waits for commit or can take
    # the claim after rollback, even if its HTTP request reached another process.
    identifier = session.scalar(
        insert(Idempotency)
        .values(
            id=uid(),
            user_id=ctx.user.id,
            operation=operation,
            key=key,
            request_hash=digest,
            response={},
        )
        .on_conflict_do_nothing(index_elements=["user_id", "operation", "key"])
        .returning(Idempotency.id)
    )
    if identifier is None:
        prior = session.scalars(
            select(Idempotency).where(
                Idempotency.user_id == ctx.user.id,
                Idempotency.operation == operation,
                Idempotency.key == key,
            )
        ).one()
        if prior.request_hash != digest:
            raise HTTPException(409, "同一幂等键对应的参数已经改变")
        if prior.response.get("scope") != scope:
            raise HTTPException(403, "权限范围已变化，请重新查询")
        job_id = args.get("job_id")
        if isinstance(job_id, str) and spec.name in {
            "apply_import",
            "resolve_conflicts",
            "rollback_import",
        }:
            visible_job(ctx, job_id)
        return prior.response["data"]
    output = (
        _prepare(ctx, spec, args, scope) if spec.confirm else spec.execute(ctx, args)
    )
    data = jsonable_encoder(output)
    session.execute(
        update(Idempotency)
        .where(Idempotency.id == identifier)
        .values(response={"scope": scope, "data": data})
    )
    session.add(
        Audit(actor_id=ctx.user.id, action="mcp." + spec.name, object_id=identifier)
    )
    return data
