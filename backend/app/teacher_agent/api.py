"""教师浏览器路由，以及供 Pi 和 DSH 使用的无状态 MCP 接口。"""

import json
from functools import cached_property
from typing import Annotated

from fastapi import APIRouter, Body, Depends, FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..access import authenticated, find_login, get_session, login_user
from ..db import User
from .contract import (
    MCP_QUERY_TOOL,
    MCP_SERVER,
    ConversationDetail,
    ConversationSummary,
    CreateConversationRequest,
    PlannerConfigError,
    QuerySpec,
    ResourceNotFoundError,
    ResultEnvelope,
    RetryableToolInputError,
    TeacherAgentError,
    TurnRequest,
    TurnResponse,
    export_paper_tool_input_schema,
    export_schemas,
)
from .conversation import ActorContext, TeacherQueryEngine
from .dsh_tools import TOOLS as DSH_TOOLS, call_tool
from .planner import PlanRequest, PlanResult, QueryPlanner, build_planner, teacher_agent_config
from .query_runs import query_scope


PREFIX = "/api/v1/teacher-agent"
router = APIRouter(prefix=PREFIX, tags=["teacher-agent"])
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100)]
McpBearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]


class _ConfiguredPlanner:
    @cached_property
    def planner(self) -> QueryPlanner:
        return build_planner()

    def plan(self, request: PlanRequest) -> PlanResult:
        return self.planner.plan(request)

    @property
    def mode(self):
        return self.planner.mode

    @property
    def freeform_chat(self):
        return getattr(self.planner, "freeform_chat", False)

    def analyze(self, request, issue_token):
        return self.planner.analyze(request, issue_token)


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
    if error.status_code == 503:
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
    )
    app.add_middleware(_NoStore)
    app.add_exception_handler(TeacherAgentError, domain_error)


def actor(user: Annotated[User, Depends(authenticated)], session=Depends(get_session)) -> ActorContext:
    try:
        return ActorContext.from_user(user)
    finally:
        session.rollback()


def get_engine(request: Request) -> TeacherQueryEngine:
    return request.app.state.teacher_query_engine


TeacherActor = Annotated[ActorContext, Depends(actor)]
TeacherEngine = Annotated[TeacherQueryEngine, Depends(get_engine)]


@router.get("/schemas")
def schemas(current: TeacherActor) -> dict:
    try:
        config, _ = teacher_agent_config()
        shared = config.shares_review_endpoint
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
) -> list[ConversationSummary]:
    return engine.list_conversations(current, limit=limit, offset=offset)

@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, current: TeacherActor, engine: TeacherEngine) -> ConversationDetail:
    return engine.get_conversation(current, conversation_id)

@router.post("/conversations/{conversation_id}/turns")
def submit_turn(
    conversation_id: str,
    body: TurnRequest,
    idempotency_key: IdempotencyKey,
    current: TeacherActor,
    engine: TeacherEngine,
) -> TurnResponse:
    return engine.submit_turn(current, conversation_id, body, idempotency_key=idempotency_key)

@router.delete("/conversations/{conversation_id}", status_code=204)
def archive_conversation(conversation_id: str, current: TeacherActor, engine: TeacherEngine) -> Response:
    engine.archive_conversation(current, conversation_id)
    return Response(status_code=204)

@router.get("/runs/{run_id}")
def replay_run(run_id: str, current: TeacherActor, engine: TeacherEngine) -> ResultEnvelope:
    return engine.replay_run(current, run_id)


PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = {"2025-03-26", "2025-06-18", PROTOCOL_VERSION}
PI_CALL_ID = "pi-mcp-adapter/toolCallId"
PAPER_TOOL = {
    "name": MCP_QUERY_TOOL,
    "description": "查询论文。传入 spec 发起新查询，或传入 patch 修改上一条查询，每次仅传其中一个。",
    "inputSchema": export_paper_tool_input_schema(),
}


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


def _tool_result(data, *, text=None, is_error=False):
    return {
        "content": [{"type": "text", "text": text if text is not None else json.dumps(data, ensure_ascii=False)}],
        "isError": is_error,
        "structuredContent": data,
    }


async def _call_paper_tool(engine, request_id, params, token):
    if not token:
        raise ResourceNotFoundError("本轮查询授权无效")
    arguments = params.get("arguments", {})
    if params.get("name") != PAPER_TOOL["name"] or not isinstance(arguments, dict):
        return _error(request_id, -32602, "Invalid tool name or arguments")
    try:
        view = await run_in_threadpool(
            engine.query_for_agent, token, arguments, _call_id(request_id, params.get("_meta")),
        )
    except RetryableToolInputError as error:
        message = str(error)
        return _result(request_id, _tool_result({"code": error.code, "message": message}, text=message, is_error=True))
    if "clarification" in view:
        return _result(request_id, _tool_result(
            {"code": "CLARIFICATION_NEEDED", "clarification": view["clarification"]},
        ))
    run_id = view["query_run_id"]
    references = {key: f"[{run_id}:{key}]" for key in view["metrics"]}
    return _result(request_id, _tool_result({**view, "metric_refs": references}))


def _list_tools(sessions, token):
    if not token:
        return [PAPER_TOOL]
    with sessions() as session:
        login = find_login(session, token)
        if login is None:
            return [PAPER_TOOL]
        ActorContext.from_user(login_user(session, login))
        return DSH_TOOLS


def _call_dsh_tool(sessions, token, name, arguments, base_url):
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
        tools = await run_in_threadpool(_list_tools, engine.sessions, token)
        return _result(request_id, {"tools": tools})
    if method == "tools/call":
        name = params.get("name")
        if any(tool["name"] == name for tool in DSH_TOOLS):
            result = await run_in_threadpool(
                _call_dsh_tool, engine.sessions, token, name, params.get("arguments", {}),
                str(request.base_url).rstrip("/"),
            )
            return _result(request_id, result)
        return await _call_paper_tool(engine, request_id, params, token)
    return _error(request_id, -32601, "Method not found")
