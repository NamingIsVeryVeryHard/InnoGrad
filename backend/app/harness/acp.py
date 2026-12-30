from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from .channel import Channel, Workspace
from .contracts import (
    PlannerInvalidOutputError,
    PlannerUnavailableError,
    VerifyReceipts,
)
from .transport import _object, _require, _text, json_array, open_process

if TYPE_CHECKING:
    from .dsh import DshTurn


class AcpClient:
    def __init__(self, io: Channel, sequence: int = 0) -> None:
        self.io = io
        self.sequence = sequence
        self.closed = False

    def request(
        self, method: str, params: dict[str, object], turn: "DshTurn | None" = None,
    ) -> dict[str, object]:
        self.sequence += 1
        self.io.send({"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params})
        while True:
            event = self.io.read()
            _require(event.get("jsonrpc") == "2.0")
            if "id" in event:
                key = event["id"]
                _require(type(key) is int and key == self.sequence and "method" not in event)
                if "error" in event:
                    raise PlannerUnavailableError("ACP 请求失败，请检查模型服务和连接配置")
                _require(not self.io.buffered)
                return _object(event.get("result"))
            _require("error" not in event and "result" not in event)
            if turn is None:
                raise PlannerInvalidOutputError("ACP 请求收到意外会话事件")
            update = _object(event.get("params"))
            _require(update.get("sessionId") == params["sessionId"])
            if event.get("method") == "_innograd/preview":
                turn.preview(update)
            else:
                _require(event.get("method") == "session/update")
                turn.update(_object(update.get("update")))

    def run(
        self, home: str | Path, model: str, servers: list[dict[str, object]],
        prompt: str, turn: "DshTurn", session_id: str | None,
    ) -> str:
        if not self.sequence:
            hello = self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
            _require(hello.get("protocolVersion") == 1)
        params: dict[str, object] = {"cwd": str(home), "mcpServers": servers}
        if session_id:
            session = self.request("session/resume", {**params, "sessionId": session_id})
            _require(session.get("sessionId", session_id) == session_id)
        else:
            session = self.request("session/new", params)
            session_id = _text(session.get("sessionId"))
        options = map(_object, json_array(session.get("configOptions")))
        targets = [option.get("currentValue") for option in options if option.get("id") == "model"]
        _require(len(targets) == 1 and turn.matches_model(_text(targets[0]), model))
        result = self.request("session/prompt", {
            "sessionId": session_id, "prompt": [{"type": "text", "text": prompt}],
        }, turn)
        reason = result.get("stopReason")
        if reason == "max_tokens":
            raise PlannerInvalidOutputError("模型回答达到长度上限，未能完成")
        if reason == "cancelled":
            raise PlannerUnavailableError("模型请求已取消")
        _require(reason == "end_turn" and not turn.pending)
        answer = "".join(turn.parts).strip()
        _require(answer and len(answer.encode()) <= 1024 * 1024)
        try:
            self.request("session/close", {"sessionId": session_id})
            self.closed = True
        except (PlannerUnavailableError, OSError):
            pass
        return answer


def run_acp(
    command: Sequence[str | Path], env: dict[str, str], home: str | Path, model: str,
    servers: list[dict[str, object]], prompt: str, turn: "DshTurn", timeout_seconds: float,
    verify_receipts: VerifyReceipts | None, *, session_id: str | None = None,
    workspace: Workspace | None = None,
) -> str:
    with open_process(command, env, home, timeout_seconds, turn.control, workspace) as io:
        client = AcpClient(io, workspace.sequence if workspace else 0)
        answer = client.run(home, model, servers, prompt, turn, session_id)
        if workspace:
            if client.closed:
                workspace.sequence = client.sequence
            else:
                workspace.stop()
    if verify_receipts is not None:
        verify_receipts(turn.receipts)
    return answer
