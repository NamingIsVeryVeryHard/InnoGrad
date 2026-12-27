"""Stateless MCP over HTTP. Each call authenticates and owns one database transaction."""

import json
import logging
import os
from collections.abc import Generator
from contextlib import contextmanager
from html import escape
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.orm import Session

from ..access import authenticated, find_login
from ..db import Submission
from ..harness.contracts import TeacherAgentError
from ..intake import jobs
from ..intake.paper_store import draft_of
from ..submissions.commands import CommandError
from . import auth, commands, protocol, registry
from .contracts import Context
from .protocol import Call, Message, RpcError

logger = logging.getLogger(__name__)
_BUSY = {"Retry-After": "1"}


def _bearer(request: Request) -> str | None:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        return None
    scheme, _, value = headers[0].partition(" ")
    return value.strip() if scheme.lower() == "bearer" else None


def _base(request: Request) -> str:
    return (os.getenv("MCP_PUBLIC_BASE_URL") or str(request.base_url)).rstrip("/")


def _invalid(exc: ValidationError) -> HTTPException:
    fields = [
        ".".join(map(str, item["loc"])) for item in exc.errors(include_input=False)[:10]
    ]
    return HTTPException(422, {"message": "请检查工具参数", "fields": fields})


@contextmanager
def _session(engine: Engine, write: bool) -> Generator[Session]:
    try:
        if not write:
            with Session(engine, expire_on_commit=False) as session, session.begin():
                yield session
            return
        with engine.begin() as connection:
            # SQLite otherwise commits a released outermost SAVEPOINT. Legacy
            # domain commands may commit their own session before returning.
            if engine.dialect.name == "sqlite":
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            with Session(
                connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as session:
                yield session
                session.commit()
    except ValidationError as exc:
        raise _invalid(exc) from None
    except CommandError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    except TeacherAgentError as exc:
        raise HTTPException(
            exc.status_code, {"code": exc.code, "message": str(exc)}
        ) from None
    except IntegrityError:
        raise HTTPException(409, "记录冲突，请刷新后重试") from None
    except PoolTimeout:
        raise HTTPException(503, "数据库繁忙，请稍后重试", headers=_BUSY) from None


class Gateway:
    def __init__(self, app: FastAPI, engine: Engine, root: Path) -> None:
        self.app = app
        self.engine = engine
        self.root = root
        limit = int(os.getenv("MCP_MAX_INFLIGHT", "12"))
        if limit < 1:
            raise ValueError("MCP_MAX_INFLIGHT must be positive")
        self.capacity = BoundedSemaphore(limit)
        self.admitted = BoundedSemaphore(3 * limit)

    @contextmanager
    def _active_session(self, write: bool) -> Generator[Session]:
        if not self.capacity.acquire(timeout=0.5):
            raise HTTPException(503, "系统繁忙，请稍后重试", headers=_BUSY)
        try:
            with _session(self.engine, write) as session:
                yield session
        finally:
            self.capacity.release()

    def _workspace(self, request: Request, session: Session) -> Context:
        user = authenticated(request, session)
        return Context(
            session,
            user,
            self.root,
            _base(request),
            app=self.app,
            client_id="workspace",
        )

    def workspace(self, request: Request, call: Call) -> object:
        if not self.admitted.acquire(blocking=False):
            raise HTTPException(503, "系统繁忙，请稍后重试", headers=_BUSY)
        try:
            spec = registry.REGISTRY.get(call.name)
            with self._active_session(bool(spec and spec.write)) as session:
                ctx = self._workspace(request, session)
                spec = registry.lookup(call.name, ctx.user.role, True)
                return commands.execute(ctx, spec, call.arguments)
        finally:
            self.admitted.release()

    def _dispatch(self, request: Request, packet: Message, revision: str) -> Response:
        call: Call | None = None
        if packet.method == "tools/call":
            try:
                call = Call.model_validate(packet.params)
            except ValidationError:
                raise RpcError(-32602, "Invalid tools/call params") from None
        target = registry.REGISTRY.get(call.name) if call else None
        authorized = False
        try:
            with self._active_session(bool(target and target.write)) as session:
                principal = auth.authenticate(session, _bearer(request), _base(request))
                authorized = True
                if packet.id is None:
                    return Response(status_code=202)
                writable = "write" in principal.scopes
                role = principal.user.role
                payload: dict[str, object]
                if packet.method == "tools/list":
                    if packet.params.get("cursor") is not None:
                        raise RpcError(-32602, "Invalid cursor")
                    payload = {"tools": registry.catalog(role, writable)}
                elif call is not None:
                    if target is None:
                        raise RpcError(-32602, "Unknown tool")
                    spec = registry.lookup(call.name, role, writable)
                    ctx = Context(
                        session,
                        principal.user,
                        self.root,
                        _base(request),
                        app=self.app,
                        client_id=principal.client_id,
                    )
                    payload = protocol.tool_content(
                        commands.execute(ctx, spec, call.arguments)
                    )
                else:
                    payload = protocol.handshake(packet, revision)
                return protocol.result(packet, revision, payload)
        except HTTPException as exc:
            if not authorized or call is None or exc.status_code >= 500:
                raise
            return protocol.result(
                packet,
                revision,
                protocol.tool_content(
                    {"status": exc.status_code, "detail": exc.detail},
                    error=True,
                ),
            )

    async def remote(self, request: Request) -> Response:
        origins = request.headers.getlist("origin")
        base = urlsplit(_base(request))
        if origins and origins != [f"{base.scheme}://{base.netloc}"]:
            raise HTTPException(403, "Invalid Origin")
        if not _bearer(request):
            raise HTTPException(
                401,
                "Bearer token required",
                headers={"WWW-Authenticate": auth.challenge(_base(request))},
            )
        if not self.admitted.acquire(blocking=False):
            raise HTTPException(503, "系统繁忙，请稍后重试", headers=_BUSY)
        ident: int | str | None = None
        try:
            packet = await protocol.message(request)
            ident = packet.id
            revision = protocol.version(request.headers, packet)
            return await run_in_threadpool(self._dispatch, request, packet, revision)
        except RpcError as exc:
            return exc.response(ident)
        except (ValueError, TypeError, RecursionError) as exc:
            logger.error("MCP request failed: %s", type(exc).__name__)
            return RpcError(-32603, "Internal error", 500).response(ident)
        finally:
            self.admitted.release()

    def confirm(
        self, request: Request, identifier: str, body: commands.Decision
    ) -> object:
        with _session(self.engine, True) as session:
            ctx = self._workspace(request, session)
            row = commands.owned(ctx, identifier)
            spec = registry.lookup(row.tool_name, ctx.user.role, True)
            return commands.decide(ctx, row, spec, body)

    def prompt(self, request: Request, identifier: str) -> HTMLResponse:
        with _session(self.engine, False) as session:
            ctx = self._workspace(request, session)
            row = commands.owned(ctx, identifier)
            spec = registry.lookup(row.tool_name, ctx.user.role, True)
            login = find_login(session, request.cookies.get("session"))
            info = commands.summary(row)
            identifier_value = row.arguments.get("submission_id")
            if row.tool_name == "submit_for_review" and isinstance(
                identifier_value, str
            ):
                sub = session.get(Submission, identifier_value)
                if sub is None or sub.student_id != ctx.user.id:
                    raise HTTPException(404, "工作稿不可用")
                info["draft"] = draft_of(sub)
                version = row.arguments.get(
                    "expected_version", row.arguments.get("expected_lock_version")
                )
                if (
                    info["status"] == "confirmation_required"
                    and sub.lock_version != version
                ):
                    info["status"] = "工作稿已更新，请重新发起确认"
            detail = json.dumps(
                {**info, "arguments": row.arguments}, ensure_ascii=False, indent=2
            )
            html = _PAGE.format(
                user=escape(ctx.user.name),
                description=escape(spec.description),
                detail=escape(detail),
                csrf=escape(login.csrf),
                identifier=escape(row.id),
                disabled=""
                if info["status"] == "confirmation_required"
                else "disabled",
            )
        return HTMLResponse(
            html,
            headers={
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            },
        )


_PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>InnoGrad · 操作确认</title>
<style>body{{font:16px/1.65 system-ui;max-width:42rem;margin:6vh auto;padding:1rem;color:#172d3a}}
pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f1f5f8;padding:1rem}}
button{{padding:.7rem 1.5rem;font:inherit;cursor:pointer}}button:first-child{{background:#155f56;color:white}}
</style><main data-csrf="{csrf}" data-id="{identifier}"><h1>确认代理请求</h1>
<p>{user}，请核对以下操作和具体参数。</p><p>{description}</p><pre>{detail}</pre>
<div><button value="approve" {disabled}>确认执行</button>
<button value="decline" {disabled}>拒绝</button></div><p role="status"></p></main>
<script src="/mcp/decision.js"></script></html>"""


def _script() -> Response:
    return Response(
        Path(__file__).with_name("decision.js").read_text(),
        media_type="text/javascript",
    )


def register(app: FastAPI, engine: Engine, root: Path) -> None:
    auth.validate_settings()
    gateway = Gateway(app, engine, root)
    router = APIRouter()
    router.add_api_route("/mcp", gateway.remote, methods=["POST"])
    router.add_api_route("/api/v1/workspace/mcp", gateway.workspace, methods=["POST"])
    router.add_api_route("/mcp/confirm/{identifier}", gateway.prompt, methods=["GET"])
    router.add_api_route("/mcp/decision.js", _script, methods=["GET"])
    router.add_api_route(
        "/api/v1/mcp/confirmations/{identifier}", gateway.confirm, methods=["POST"]
    )
    app.include_router(auth.router)
    app.include_router(jobs.router)
    app.include_router(router)
