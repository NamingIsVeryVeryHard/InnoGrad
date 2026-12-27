"""JSON-RPC framing shared by the stateless MCP transport and the legacy handshake."""

import base64
import json
from dataclasses import dataclass
from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from starlette.datastructures import Headers

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26")
VERSIONS = (MODERN, *LEGACY)
SERVER = {"name": "innograd", "version": "1.0"}
NAMESPACE = "io.modelcontextprotocol/"
MAX_BODY = 1024 * 1024
OBJECT = TypeAdapter(dict[str, object])


@dataclass
class RpcError(Exception):
    code: int
    message: str
    status: int = 200
    data: dict[str, object] | None = None

    def response(self, ident: object) -> JSONResponse:
        error: dict[str, object] = {"code": self.code, "message": self.message}
        if self.data is not None:
            error["data"] = self.data
        return JSONResponse(
            {"jsonrpc": "2.0", "id": ident, "error": error}, self.status
        )


class Message(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    jsonrpc: Literal["2.0"]
    id: int | str | None = None
    method: str = Field(min_length=1, max_length=128)
    params: dict[str, object] = Field(default_factory=dict)


class Call(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, object] = Field(default_factory=dict)
    meta: dict[str, object] = Field(default_factory=dict, alias="_meta")


async def message(request: Request) -> Message:
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise RpcError(-32600, "Expected application/json", 415)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BODY:
            raise RpcError(-32600, "Use the attachment upload endpoint for files", 413)
        data.extend(chunk)
    try:
        packet = Message.model_validate_json(data)
    except ValidationError as exc:
        if exc.errors(include_input=False)[0]["type"] == "json_invalid":
            raise RpcError(-32700, "Parse error", 400) from None
        raise RpcError(-32600, "Invalid Request", 400) from None
    if packet.id is None and "id" in packet.model_fields_set:
        raise RpcError(-32600, "Invalid request ID", 400)
    return packet


def _name(value: str | None) -> str | None:
    if value and value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode()
        except ValueError:
            raise RpcError(-32020, "Invalid Mcp-Name", 400) from None
    return value


def version(headers: Headers, packet: Message) -> str:
    try:
        meta = OBJECT.validate_python(packet.params.get("_meta", {}), strict=True)
    except ValidationError:
        raise RpcError(-32602, "Invalid request metadata", 400) from None
    header = headers.get("mcp-protocol-version")
    declared = meta.get(NAMESPACE + "protocolVersion")
    modern = (
        header == MODERN or declared is not None or packet.method == "server/discover"
    )
    if modern and (header is None or header != declared):
        raise RpcError(-32020, "MCP-Protocol-Version mismatch", 400)
    if header and header not in VERSIONS:
        raise RpcError(
            -32022,
            "Unsupported protocol version",
            400,
            {"supported": VERSIONS, "requested": header},
        )
    if modern and not isinstance(meta.get(NAMESPACE + "clientCapabilities"), dict):
        raise RpcError(-32602, "Missing client capabilities", 400)
    for field in ("mcp-protocol-version", "mcp-method", "mcp-name"):
        if len(headers.getlist(field)) > 1:
            raise RpcError(-32020, "Duplicate MCP metadata header", 400)
    method = headers.get("mcp-method")
    name = _name(headers.get("mcp-name"))
    if (modern or method is not None) and method != packet.method:
        raise RpcError(-32020, "Mcp-Method mismatch", 400)
    if (
        (modern and packet.method == "tools/call") or name is not None
    ) and name != packet.params.get("name"):
        raise RpcError(-32020, "Mcp-Name mismatch", 400)
    return header or LEGACY[-1]


def handshake(packet: Message, revision: str) -> dict[str, object]:
    if packet.method == "ping":
        return {}
    if packet.method == "server/discover" and revision == MODERN:
        return {"supportedVersions": VERSIONS, "capabilities": {"tools": {}}}
    if packet.method == "initialize" and revision in LEGACY:
        requested = packet.params.get("protocolVersion")
        if not isinstance(requested, str) or not all(
            isinstance(packet.params.get(field), dict)
            for field in ("clientInfo", "capabilities")
        ):
            raise RpcError(-32602, "Invalid initialize params")
        return {
            "protocolVersion": requested if requested in LEGACY else LEGACY[0],
            "serverInfo": SERVER,
            "capabilities": {"tools": {}},
        }
    raise RpcError(-32601, "Method not found", 404 if revision == MODERN else 200)


def tool_content(data: object, *, error: bool = False) -> dict[str, object]:
    structured = (
        OBJECT.validate_python(data) if isinstance(data, dict) else {"items": data}
    )
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(structured, ensure_ascii=False, allow_nan=False),
            }
        ],
        "structuredContent": structured,
        "isError": error,
    }


def result(packet: Message, revision: str, payload: dict[str, object]) -> JSONResponse:
    if revision == MODERN:
        payload = {
            **payload,
            "resultType": "complete",
            "_meta": {NAMESPACE + "serverInfo": SERVER},
        }
        if packet.method in {"tools/list", "server/discover"}:
            payload.update(ttlMs=0, cacheScope="private")
    return JSONResponse({"jsonrpc": "2.0", "id": packet.id, "result": payload})
