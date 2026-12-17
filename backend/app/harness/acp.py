from contextlib import suppress

from ..teacher_agent.contract import PlannerInvalidOutputError, PlannerUnavailableError
from .transport import _object, _require, _text, open_process


class AcpClient:
    def __init__(self, io):
        self.io = io
        self.sequence = 0

    def request(self, method, params, turn=None):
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
                _require(not self.io.buffer)
                return _object(event.get("result"))
            _require("error" not in event and "result" not in event)
            _require(turn is not None)
            update = _object(event.get("params"))
            _require(update.get("sessionId") == params["sessionId"])
            if event.get("method") == "_innograd/preview":
                turn.preview(update)
            else:
                _require(event.get("method") == "session/update")
                turn.update(_object(update.get("update")))

    def run(self, home, model, servers, prompt, turn, session_id):
        hello = self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        _require(hello.get("protocolVersion") == 1)
        params = {"cwd": str(home), "mcpServers": servers}
        if session_id:
            session = self.request("session/resume", {**params, "sessionId": session_id})
            _require(session.get("sessionId", session_id) == session_id)
        else:
            session = self.request("session/new", params)
            session_id = _text(session.get("sessionId"))
        options = session.get("configOptions")
        _require(isinstance(options, list))
        targets = [option.get("currentValue") for option in options if _object(option).get("id") == "model"]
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
        with suppress(PlannerUnavailableError, OSError):
            self.request("session/close", {"sessionId": session_id})
        return answer


def run_acp(command, env, home, model, servers, prompt, turn, timeout_seconds, verify_receipts,
            *, session_id=None):
    with open_process(command, env, home, timeout_seconds, turn.control) as io:
        answer = AcpClient(io).run(home, model, servers, prompt, turn, session_id)
    if verify_receipts is not None:
        verify_receipts(turn.receipts)
    return answer
