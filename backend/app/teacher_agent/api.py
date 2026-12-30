"""教师浏览器路由，以及供 Pi 和 DSH 使用的无状态 MCP 接口。"""

import asyncio
import json
import os
from collections.abc import Callable
from contextvars import copy_context
from contextlib import asynccontextmanager, suppress
from functools import cached_property, partial
from typing import Annotated, Literal, NotRequired, TypedDict, cast

from fastapi import APIRouter, Body, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..access import authenticated, find_login, get_session, login_user
from ..db import AgentRun, QueryConversation, User
from ..harness import runs
from ..harness.native import NativeSession
from ..harness.runtime import can_steer
from ..harness.memory import Preferences, read_preferences, save_preferences, search_history
from ..harness.sessions import SessionChange, SessionStatus
from .surface import surface_messages
from .contract import (
    MCP_SERVER,
    ConcurrencyConflictError,
    ConversationDetail,
    ConversationSummary,
    CreateConversationRequest,
    PlannerConfigError,
    PlannerUnavailableError,
    ResourceNotFoundError,
    SurfaceAction,
    QuerySpec,
    ResultEnvelope,
    RetryableToolInputError,
    SurfaceUpdate,
    TeacherAgentError,
    TurnTimelineItem,
    TurnRequest,
    TurnResponse,
    export_schemas,
)
from .conversation import ActorContext, TeacherQueryEngine
from .mcp_tools import PUBLIC_TOOLS, TOOLS, TOOL_NAMES, TOOL_TITLES, call_tool
from .planner import QueryPlanner, build_planner, teacher_agent_config
from .query_runs import query_scope


@asynccontextmanager
async def _lifespan(app: FastAPI):
    active = app.state.teacher_query_engine.active_turns

    async def maintain_leases():
        while True:
            await asyncio.sleep(10)
            await run_in_threadpool(active.heartbeat)

    await run_in_threadpool(active.heartbeat)
    maintenance = asyncio.create_task(maintain_leases())
    try:
        yield
    finally:
        maintenance.cancel()
        with suppress(asyncio.CancelledError):
            await maintenance
        planner = app.state.teacher_query_engine.planner
        if close := getattr(planner, "close", None):
            await run_in_threadpool(close)


PREFIX = "/api/v1/teacher-agent"
router = APIRouter(prefix=PREFIX, tags=["teacher-agent"], lifespan=_lifespan)
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100)]
McpBearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class _ConfiguredPlanner:
    @cached_property
    def planner(self) -> QueryPlanner:
        return build_planner()

    @property
    def mode(self) -> str:
        return self.planner.mode

    def close(self):
        if close := getattr(self.__dict__.get("planner"), "close", None):
            close()

    def uses_native_history(self, session: NativeSession) -> bool:
        return bool(session.prior) and self.planner.uses_native_history(session)

    def analyze(self, request, issue_token):
        return self.planner.analyze(request, issue_token)

    def revise(self, question: str, rejected: str, error: str, available: list[dict[str, object]],
               *, session: NativeSession | None = None) -> str:
        return self.planner.revise(question, rejected, error, available, session=session)

    def render_surface(self, available: dict[str, object]) -> str:
        return self.planner.render_surface(available)


class _NoStore:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or not (
            scope["path"] == PREFIX or scope["path"].startswith(PREFIX + "/")
        ):
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_no_store)


async def domain_error(_request: Request, error: TeacherAgentError):
    headers = {}
    if error.status_code in (429, 503):
        delay = error.retry_after_seconds
        headers["Retry-After"] = str(5 if delay is None else delay)
    return JSONResponse(
        {"detail": str(error), "code": error.code},
        status_code=error.status_code,
        headers=headers,
    )


def register(app: FastAPI, *, planner: QueryPlanner | None = None) -> None:
    app.state.teacher_query_engine = TeacherQueryEngine(
        app.state.sessions, planner=planner if planner is not None else _ConfiguredPlanner(),
        session_root=app.state.file_root.resolve() / ".agent-sessions",
    )
    app.state.turn_admission = None
    app.add_middleware(_NoStore)
    app.add_exception_handler(TeacherAgentError, domain_error)


def actor(request: Request, session=Depends(get_session)) -> ActorContext:
    # Return the DB connection before another worker is needed under load.
    try:
        return ActorContext.from_user(authenticated(request, session))
    finally:
        session.rollback()


def get_engine(request: Request) -> TeacherQueryEngine:
    return request.app.state.teacher_query_engine


TeacherActor = Annotated[ActorContext, Depends(actor)]
TeacherEngine = Annotated[TeacherQueryEngine, Depends(get_engine)]


@router.get("/harness")
def harness(current: TeacherActor, engine: TeacherEngine) -> dict[str, object]:
    try:
        mode = engine.planner.mode
    except PlannerConfigError:
        mode = "disabled"
    with engine.sessions() as session:
        user = session.get_one(User, current.user_id)
        history = runs.recent(session, user.id, query_scope(session, user)[1])
        reviews = runs.review_counts(session, user)
    return {"runtime": mode, "can_steer": can_steer(mode), "runs": history,
            "preferences": read_preferences(engine, current), "reviews": reviews}


@router.put("/preferences")
def preferences(body: Preferences, current: TeacherActor, engine: TeacherEngine) -> Preferences:
    return save_preferences(engine, current, body)


@router.get("/history")
def history(current: TeacherActor, engine: TeacherEngine,
            q: Annotated[str, Query(min_length=1, max_length=200)]) -> list[ConversationSummary]:
    return search_history(engine, current, q)


@router.get("/schemas")
def schemas(current: TeacherActor) -> dict:
    try:
        teacher_agent_config()
        shared = True
    except PlannerConfigError:
        shared = None
    return {**export_schemas(), "shares_review_endpoint": shared}

@router.post("/query")
def query(
    body: Annotated[QuerySpec, Body(discriminator="domain")],
    current: TeacherActor,
    engine: TeacherEngine,
) -> ResultEnvelope:
    return engine.execute_spec(current, body)

@router.get("/dsh-scope")
def dsh_scope(authorization: McpBearer, session=Depends(get_session)) -> dict:
    user = login_user(session, find_login(session, authorization.credentials if authorization else None))
    current = ActorContext.from_user(user)
    _, scope = query_scope(session, user)
    return {"teacher_id": current.user_id, "role": current.role, "scope": scope}


@router.post("/mcp")
@router.api_route("/mcp", methods=["GET", "DELETE"], include_in_schema=False)
async def mcp(request: Request, authorization: McpBearer, engine: TeacherEngine) -> Response:
    return await handle_mcp(request, engine, authorization.credentials if authorization else None)

@router.post("/conversations", status_code=201)
def create_conversation(
    body: CreateConversationRequest,
    idempotency_key: IdempotencyKey,
    current: TeacherActor,
    engine: TeacherEngine,
) -> ConversationSummary:
    return engine.create_conversation(
        current, domain=body.domain, title=body.title, idempotency_key=idempotency_key,
    )

@router.get("/conversations")
def list_conversations(
    current: TeacherActor,
    engine: TeacherEngine,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    status: SessionStatus = "active",
) -> list[ConversationSummary]:
    return engine.list_conversations(current, limit=limit, offset=offset, status=status)


@router.patch("/conversations/{conversation_id}")
def update_conversation(
    conversation_id: str, body: SessionChange, current: TeacherActor, engine: TeacherEngine,
) -> ConversationSummary:
    return engine.update_conversation(current, conversation_id, body)

@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, current: TeacherActor, engine: TeacherEngine) -> ConversationDetail:
    return engine.get_conversation(current, conversation_id)


def _with_surface(turn: TurnTimelineItem) -> TurnTimelineItem:
    if turn.messages or turn.access_revoked or not (turn.answer or turn.run_ids):
        return turn
    return turn.model_copy(update={"messages": surface_messages(turn.answer, turn.run_ids)})

class _TurnAdmission:
    def __init__(self):
        try:
            self.limit = int(os.getenv("TEACHER_AGENT_MAX_CONCURRENCY", "4"))
            self.timeout = int(os.getenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "5"))
            if self.limit < 1 or self.timeout < 0:
                raise ValueError
        except ValueError:
            raise PlannerConfigError("规划服务超时或并发配置无效") from None
        self.slots = asyncio.BoundedSemaphore(self.limit)
        self.waiting = 0

    async def run(self, submit: Callable[[], TurnResponse]) -> TurnResponse:
        if self.waiting >= self.limit:
            raise PlannerUnavailableError("规划服务繁忙", retry_after_seconds=1)
        self.waiting += 1
        try:
            async with asyncio.timeout(self.timeout):
                await self.slots.acquire()
        except TimeoutError:
            raise PlannerUnavailableError("规划服务繁忙", retry_after_seconds=1) from None
        finally:
            self.waiting -= 1

        # The blocking call owns the slot even if the HTTP request is cancelled.
        try:
            worker = asyncio.get_running_loop().run_in_executor(None, copy_context().run, submit)
        except BaseException:
            self.slots.release()
            raise
        worker.add_done_callback(self._finished)
        return await asyncio.shield(worker)

    def _finished(self, worker: asyncio.Future[TurnResponse]) -> None:
        self.slots.release()
        if not worker.cancelled():
            worker.exception()  # Also retrieve failures after client cancellation.


@router.post("/conversations/{conversation_id}/turns")
async def submit_turn(
    request: Request,
    conversation_id: str,
    body: TurnRequest,
    idempotency_key: IdempotencyKey,
    current: TeacherActor,
    engine: TeacherEngine,
) -> TurnResponse:
    submit = partial(engine.submit_turn, current, conversation_id, body, idempotency_key=idempotency_key)
    if body.input.mode != "natural_language":
        response = await run_in_threadpool(submit)
    elif os.getenv("HARNESS_RUNNER") == "1":
        execution_timeout = 2 * int(os.getenv("TEACHER_AGENT_TIMEOUT_SECONDS", "120"))
        queued = partial(engine.queued_turn, current, conversation_id, body, idempotency_key=idempotency_key)
        response = await run_in_threadpool(queued, enqueue=True)
        key = current.user_id, conversation_id, idempotency_key
        loop = asyncio.get_running_loop()
        started = None
        delay = 0.03
        while response is None:
            if await request.is_disconnected():
                raise HTTPException(499, "客户端已断开")
            await asyncio.sleep(delay)
            state = await run_in_threadpool(runs.pending, engine.sessions, key)
            if state is None:
                response = await run_in_threadpool(queued, enqueue=False)
            elif state == "queued":
                started = None
                delay = min(0.5, delay * 2)
            else:
                if started is None:
                    started = loop.time()
                elapsed = loop.time() - started
                if elapsed >= execution_timeout:
                    raise PlannerUnavailableError("任务仍在处理中，可在会话中查看进度", retry_after_seconds=1)
                delay = 0.03 if elapsed < 1 else min(0.5, delay * 2)
    else:
        if request.app.state.turn_admission is None:
            request.app.state.turn_admission = _TurnAdmission()
        response = await request.app.state.turn_admission.run(submit)
    return response.model_copy(update={"turn": _with_surface(response.turn)})

class StopTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["stop"]


class SteerTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["steer"]
    message: str = Field(min_length=1, max_length=2000)


_RUNTIME = "/conversations/{conversation_id}/turns/{key}/runtime"


class _SurfaceMessage(TypedDict):
    version: str
    createSurface: NotRequired[dict[str, object]]


class _PreviewSurface(TypedDict):
    messages: list[_SurfaceMessage]
    bindings: list[object]


class _Preview(TypedDict):
    phase: str
    text: str
    surface: NotRequired[_PreviewSurface]


class _JournalEvent(TypedDict):
    seq: int


class _RuntimeEvent(_JournalEvent):
    steps: list[dict[str, str]]
    activity: NotRequired[str | None]
    preview: NotRequired[_Preview]
    steering: NotRequired[object]


def _events(
    engine: TeacherQueryEngine, identity: tuple[str, str, str], token: str | None, after: int,
) -> tuple[list[_RuntimeEvent], str]:
    with engine.sessions() as session:
        user = login_user(session, find_login(session, token))
        if ActorContext.from_user(user).user_id != identity[0]:
            raise ResourceNotFoundError("运行记录不可用")
        conversation = session.get(QueryConversation, identity[1])
        row = session.get(AgentRun, identity)
        if (not conversation or conversation.status != "active" or conversation.teacher_id != user.id
                or not row or row.scope_digest != query_scope(session, user)[1]):
            raise ResourceNotFoundError("运行记录不可用")
        journal = cast(list[_JournalEvent], row.events)
        snapshot = cast(Callable[[AgentRun, int], _RuntimeEvent], runs.snapshot)
        events = [snapshot(row, i) for i, event in enumerate(journal, 1) if event["seq"] > after]
    if row.status in ("waiting", "running") and journal[-1]["seq"] >= after:
        get_preview = cast(Callable[[tuple[str, str, str], str], _Preview | None], engine.active_turns.preview)
        preview = cast(_Preview | None, row.preview) if row.request else get_preview(identity, row.owner)
        if preview is not None:
            if not events:
                events.append(snapshot(row, len(journal)))
            events[-1]["preview"] = preview
    for state in events:
        if state["steps"] and state["steps"][-1]["status"] == "running":
            state["activity"] = TOOL_TITLES.get(state["steps"][-1]["tool"])
    return events, row.status


@router.get(_RUNTIME)
def turn_runtime(conversation_id: str, key: str, request: Request, current: TeacherActor, engine: TeacherEngine):
    identity = (current.user_id, conversation_id, key)
    events, _ = _events(engine, identity, request.cookies.get("session"), 0)
    state = events[-1]
    state["steering"] = engine.active_turns.update(identity)["steering"]
    return state


def _prose(message: _SurfaceMessage) -> tuple[str, str] | None:
    match message.get("createSurface"):
        case {
            "surfaceId": str(surface_id),
            "components": [{"id": "root", "component": "Text", "text": str(text)}],
        }:
            return surface_id, text
        case _:
            return None


def _stream_preview(previous: _Preview | None, current: _Preview) -> dict[str, object]:
    # A connection starts with a snapshot. The journal seq can stay constant
    # across many preview updates, so only diff against this connection's last frame.
    before = previous.get("surface") if previous else None
    after = current.get("surface")
    if (not before or not after or before["bindings"] != after["bindings"]
            or before["messages"][0]["version"] != "1.0" or after["messages"][0]["version"] != "1.0"):
        return dict(current)

    old, new = before["messages"], after["messages"]
    start = 0
    delta: dict[str, object] = {}
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    # TeacherStream replaces its last prose message as more text arrives.
    if start == len(old) - 1 and start < len(new):
        match _prose(old[start]), _prose(new[start]):
            case (old_id, prefix), (new_id, text) if old_id == new_id and text.startswith(prefix):
                delta["appendText"] = text[len(prefix):]
                start += 1
            case _:
                pass
    delta.update(start=start, messages=new[start:])
    return {"phase": current["phase"], "text": current["text"], "delta": delta}


@router.get(_RUNTIME + "/events")
async def runtime_events(conversation_id: str, key: str, request: Request, current: TeacherActor,
                         engine: TeacherEngine, after: Annotated[int, Query(ge=0)] = 0,
                         last_event_id: Annotated[int | None, Header(ge=0)] = None):
    identity = (current.user_id, conversation_id, key)
    token = request.cookies.get("session")
    cursor = max(after, last_event_id or 0)
    initial = await run_in_threadpool(_events, engine, identity, token, cursor)

    async def stream():
        pending, status = initial
        position = cursor
        ticks = 0
        previous = None
        while True:
            for event in pending:
                if event == previous:
                    continue
                frame = event
                if previous and "preview" in event:
                    frame = {**event, "preview": _stream_preview(previous.get("preview"), event["preview"])}
                previous = event
                position = event["seq"]
                yield f"id: {position}\ndata: {json.dumps(frame)}\n\n"
            if status not in runs.ACTIVE or await request.is_disconnected():
                return
            await asyncio.sleep(0.12)
            ticks += 1
            if ticks % 125 == 0:
                yield ": keepalive\n\n"
            try:
                pending, status = await run_in_threadpool(_events, engine, identity, token, position)
            except (TeacherAgentError, HTTPException):
                return

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "X-Accel-Buffering": "no", "Cache-Control": "no-store",
    })


@router.post(_RUNTIME)
def control_turn(conversation_id: str, key: str, request: Request, current: TeacherActor, engine: TeacherEngine,
                 body: Annotated[StopTurn | SteerTurn, Body(discriminator="action")]):
    identity = (current.user_id, conversation_id, key)
    if engine.active_turns.update(identity)["status"] == "finished":
        raise ConcurrencyConflictError("本轮未启动或已经结束")
    _events(engine, identity, request.cookies.get("session"), 0)
    return engine.active_turns.update(identity, body.action, body.message if isinstance(body, SteerTurn) else None)


@router.delete("/conversations/{conversation_id}", status_code=204)
def archive_conversation(conversation_id: str, current: TeacherActor, engine: TeacherEngine) -> Response:
    engine.archive_conversation(current, conversation_id)
    return Response(status_code=204)

@router.get("/runs/{run_id}")
def replay_run(run_id: str, current: TeacherActor, engine: TeacherEngine) -> ResultEnvelope:
    return engine.replay_run(current, run_id)


@router.post("/runs/{run_id}/drilldown")
def drilldown(run_id: str, body: SurfaceAction, current: TeacherActor, engine: TeacherEngine,
              region: Literal["main", "detail", "inline"] = "main") -> SurfaceUpdate | dict[str, ResultEnvelope]:
    return engine.drilldown(current, run_id, body, region)


PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = {"2025-03-26", "2025-06-18", PROTOCOL_VERSION}
PI_CALL_ID = "pi-mcp-adapter/toolCallId"


def _result(request_id, value):
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": value})


def _error(request_id, code, message, *, status=200):
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}},
                        status_code=status)


def _parse_constant(_value):
    raise ValueError("JSON constants must be finite")


def _call_id(request_id, metadata):
    adapter_id = metadata.get(PI_CALL_ID) if isinstance(metadata, dict) else None
    if isinstance(adapter_id, str) and adapter_id:
        return adapter_id
    return f"rpc:{json.dumps(request_id)}"


def _tool_result(data: object, *, is_error: bool = False) -> dict[str, object]:
    return {
        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
        "isError": is_error,
        "structuredContent": data,
    }


async def _call_turn_tool(
    engine: TeacherQueryEngine, request_id: object, name: str, arguments: dict[str, object],
    metadata: object, token: str,
) -> JSONResponse:
    try:
        view = await run_in_threadpool(
            engine.query_for_agent, token, arguments, _call_id(request_id, metadata), name,
        )
    except RetryableToolInputError as error:
        message = str(error)
        return _result(request_id, _tool_result({"code": error.code, "message": message}, is_error=True))
    if "clarification" in view:
        return _result(request_id, _tool_result(
            {"code": "CLARIFICATION_NEEDED", "clarification": view["clarification"]},
        ))
    return _result(request_id, _tool_result(view))


def _call_session_tool(
    sessions: sessionmaker[Session], token: str | None, name: str, arguments: dict[str, object], base_url: str,
) -> dict[str, object]:
    with sessions.begin() as session:
        user = login_user(session, find_login(session, token))
        ActorContext.from_user(user)
        try:
            return _tool_result(call_tool(session, user, name, arguments, base_url))
        except ValidationError as error:
            issues = [{"field": ".".join(map(str, issue["loc"])), "message": issue["msg"]}
                      for issue in error.errors(include_input=False, include_url=False)]
            return _tool_result({"code": "INVALID_ARGUMENTS", "issues": issues}, is_error=True)
        except TeacherAgentError as error:
            return _tool_result({"code": error.code, "message": str(error)}, is_error=True)


async def handle_mcp(request: Request, engine: TeacherQueryEngine, token: str | None) -> Response:
    if "origin" in request.headers:
        return _error(None, -32600, "Origin not allowed", status=403)
    if request.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    protocol = request.headers.get("MCP-Protocol-Version")
    if protocol is not None and protocol not in SUPPORTED_VERSIONS:
        return _error(None, -32600, "Unsupported MCP protocol version", status=400)
    if request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
        return _error(None, -32600, "Content-Type must be application/json", status=415)
    try:
        packet = json.loads(await request.body(), parse_constant=_parse_constant)
    except (ValueError, RecursionError):
        return _error(None, -32700, "Parse error", status=400)

    if not isinstance(packet, dict) or packet.get("jsonrpc") != "2.0" or not isinstance(packet.get("method"), str):
        return _error(None, -32600, "Invalid Request", status=400)
    packet = cast(dict[str, object], packet)
    request_id = packet.get("id")
    method = packet["method"]
    params = packet.get("params", {})
    notification = "id" not in packet
    if not notification and type(request_id) not in (str, int):
        return _error(None, -32600, "Invalid Request", status=400)
    if not isinstance(params, dict):
        if notification:
            return Response(status_code=400)
        return _error(request_id, -32602, "Invalid params")
    if notification:
        return Response(status_code=202)

    params = cast(dict[str, object], params)
    if method == "initialize":
        requested = params.get("protocolVersion")
        if not isinstance(requested, str) or not isinstance(params.get("capabilities"), dict) or not isinstance(
            params.get("clientInfo"), dict
        ):
            return _error(request_id, -32602, "Invalid initialize params")
        return _result(request_id, {
            "protocolVersion": requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": MCP_SERVER, "version": "1"},
        })
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS if token and token.startswith("turn_") else PUBLIC_TOOLS})
    if method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOL_NAMES or not isinstance(arguments, dict):
            return _error(request_id, -32602, "Invalid tool name or arguments")
        payload = cast(dict[str, object], arguments)
        if token and token.startswith("turn_"):
            return await _call_turn_tool(engine, request_id, name, payload, params.get("_meta"), token)
        result = await run_in_threadpool(
            _call_session_tool, engine.sessions, token, name, payload, str(request.base_url).rstrip("/"),
        )
        return _result(request_id, result)
    return _error(request_id, -32601, "Method not found")
