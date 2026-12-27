"""Expose one configured remote InnoGrad server to a local stdio MCP host."""

import base64
import json
import os
import sys
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from .protocol import MAX_BODY, NAMESPACE, OBJECT, Message


def _error(ident: object, code: int, message: str) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def _headers(message: Message) -> dict[str, str]:
    meta = OBJECT.validate_python(message.params.get("_meta", {}))
    revision = meta.get(NAMESPACE + "protocolVersion")
    if not isinstance(revision, str):
        return {}
    headers = {"MCP-Protocol-Version": revision, "Mcp-Method": message.method}
    name = message.params.get("name")
    if message.method == "tools/call" and isinstance(name, str):
        if not name.isascii() or not name.isprintable() or name.startswith("=?base64?"):
            encoded = base64.b64encode(name.encode()).decode("ascii")
            name = f"=?base64?{encoded}?="
        headers["Mcp-Name"] = name
    return headers


def forward(
    client: httpx.Client, endpoint: str, frame: bytes
) -> dict[str, object] | None:
    if len(frame) > MAX_BODY:
        return _error(None, -32600, "Request too large")
    try:
        message = Message.model_validate_json(frame)
        headers = _headers(message)
    except ValidationError:
        return _error(None, -32600, "Invalid request")
    if message.id is None:
        return None
    try:
        response = client.post(endpoint, content=frame, headers=headers)
        packet = OBJECT.validate_json(response.content)
        if packet.get("jsonrpc") == "2.0" and packet.get("id") == message.id:
            return packet
    except httpx.HTTPError:
        return _error(message.id, -32603, "InnoGrad unavailable")
    except (ValueError, UnicodeError):
        return _error(message.id, -32603, "Invalid transport data")
    return _error(message.id, -32603, f"InnoGrad HTTP {response.status_code}")


def main() -> None:
    endpoint = os.environ["INNOGRAD_MCP_URL"]
    target = urlsplit(endpoint)
    if target.scheme != "https" and not (
        target.scheme == "http" and target.hostname in {"localhost", "::1", "127.0.0.1"}
    ):
        raise SystemExit("Use HTTPS or a local loopback endpoint")
    headers = {
        "Authorization": "Bearer " + os.environ["INNOGRAD_MCP_TOKEN"],
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    with httpx.Client(headers=headers, trust_env=False, timeout=60) as client:
        while frame := sys.stdin.buffer.readline(MAX_BODY + 2):
            if not frame.endswith(b"\n") and len(frame) > MAX_BODY:
                while tail := sys.stdin.buffer.readline(MAX_BODY):
                    if tail.endswith(b"\n"):
                        break
            result = forward(client, endpoint, frame.rstrip(b"\r\n"))
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
