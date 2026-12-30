"""DSH sdk-minimal with a freshly authorized ACP session per request."""

import json
import os
import re
import shutil
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from .acp import run_acp
from .channel import Workspace
from .contracts import (
    PlannerConfigError,
    PlannerInvalidOutputError,
    RetryablePlannerOutputError,
    ToolBudget,
    ToolRegistry,
    TurnControl,
    VerifyReceipts,
)
from .transport import (
    Turn,
    _object,
    _reject_constant,
    _require,
    _text,
    json_array,
    validate_config,
)

_PREFIX = "mcp__teacher__"


def _content(value: object) -> str:
    block = _object(value)
    _require(block.get("type") == "text")
    return _text(block.get("text"))


class DshTurn(Turn):
    streaming = False

    def preview(self, data: dict[str, object]) -> None:
        if self.budget is None or self.control is None:
            raise PlannerInvalidOutputError("代理返回了无效的执行事件")
        if data.get("reasoning") is True:
            self.control.reasoning()
        elif "delta" in data:
            delta = data["delta"]
            if not self.streaming or not isinstance(delta, str):
                raise PlannerInvalidOutputError("代理返回了无效的执行事件")
            self.control.stream_text(delta)
        else:
            self.streaming = True
            self.control.begin_message()

    @staticmethod
    def matches_model(target: str, model: str) -> bool:
        return json.loads(target) == ["innograd", model]

    def update(self, event: dict[str, object]) -> None:
        kind = event.get("sessionUpdate")
        if kind == "usage_update":
            return
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            message_id = _text(event.get("messageId"))
            _require(not self.pending and self.message_id in (None, message_id))
            self.message_id = message_id
            if kind == "agent_message_chunk":
                text = _content(event.get("content"))
                self.parts.append(text)
                if self.control and not self.streaming:
                    self.control.stream_text(text)
            else:
                _content(event.get("content"))
                if self.control and not self.streaming:
                    self.control.reasoning()
            return
        _require(self.budget is not None and kind in ("tool_call", "tool_call_update"))
        call_id = _text(event.get("toolCallId"))
        if kind == "tool_call":
            title = _text(event.get("title"))
            if title in self.names and event.get("status") == "in_progress":
                raise RetryablePlannerOutputError(f"函数名不完整，请使用 {_PREFIX}{title} 的完整名称。")
            name = title.removeprefix(_PREFIX)
            _require(title.startswith(_PREFIX) and event.get("status") == "in_progress")
            self.start_tool(call_id, name, _object(event.get("rawInput")))
            return
        _require(call_id in self.pending and event.get("status") in ("completed", "failed"))
        name, _ = self.pending[call_id]
        _require(event.get("title", _PREFIX + name) == _PREFIX + name)
        blocks = json_array(event.get("content"))
        _require(len(blocks) == 1)
        block = _object(blocks[0])
        _require(block.get("type") == "content")
        text = _content(block.get("content"))
        failed = event["status"] == "failed"
        details = json.loads(text.removeprefix("Error: ") if failed else text, parse_constant=_reject_constant)
        self.finish_tool(call_id, failed, {"details": details})


def run_dsh(
    *, base_url: str, model: str, api_key: str, system_prompt: str, prompt: str, timeout_seconds: float,
    workspace: Workspace | None = None,
    dsh_bin: str, api: str, mcp_url: str | None = None, token: str | None = None,
    control: TurnControl | None = None, budget: ToolBudget | None = None,
    verify_receipts: VerifyReceipts | None = None, registry: ToolRegistry | None = None,
    session_dir: Path | None = None, session_id: str | None = None,
) -> str:
    validate_config(api, base_url, model, api_key, system_prompt, timeout_seconds,
                    mcp_url, token, budget, verify_receipts, registry)
    turn = DshTurn(budget, control, registry)
    servers: list[dict[str, object]] = []
    if budget is not None:
        servers.append({"name": "teacher", "type": "http", "url": mcp_url,
                        "headers": [{"name": "Authorization", "value": f"Bearer {token}"}]})
        names = sorted(turn.names)
        pattern = r"(?<![a-zA-Z0-9_.-])(?:" + "|".join(map(re.escape, names)) + r")(?![a-zA-Z0-9_.-])"
        system_prompt = re.sub(pattern, lambda match: _PREFIX + match.group(), system_prompt)
        system_prompt += "\nACP 调用须保留完整命名空间。可调用的函数全名为 " + "、".join(
            _PREFIX + name for name in names
        )
    binary = shutil.which(dsh_bin)
    if not binary:
        raise PlannerConfigError("找不到 DSH 可执行文件")
    command: list[str | Path] = [os.path.abspath(binary), "sdk-minimal", "--patch", Path(__file__).with_suffix(".yml")]
    with (nullcontext(str(workspace.home)) if workspace else TemporaryDirectory(prefix="innograd-dsh-")) as directory:
        home = os.path.realpath(directory)
        env = {
            "PATH": str(Path(shutil.which("node") or binary).absolute().parent), "HOME": home, "DSH_HOME": str(session_dir or f"{home}/dsh"),
            "TMPDIR": home, "NODE_OPTIONS": "--max-old-space-size=512", "NO_COLOR": "1",
            "INNOGRAD_URL": base_url, "INNOGRAD_MODEL": model, "INNOGRAD_API": api,
            "INNOGRAD_KEY": api_key, "DSH_SYSTEM_PROMPT": system_prompt,
        }
        if control and budget is not None:
            env["INNOGRAD_PREVIEW"] = "1"
        cwd = session_dir.parent / "work" if session_dir else home
        return run_acp(command, env, cwd, model, servers, prompt, turn,
                       timeout_seconds, verify_receipts, session_id=session_id, workspace=workspace)
