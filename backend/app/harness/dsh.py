"""One isolated DSH sdk-minimal process and ACP session per request."""

import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from ..teacher_agent.contract import PlannerConfigError, RetryablePlannerOutputError
from .acp import run_acp
from .transport import Turn, _object, _reject_constant, _require, _text, validate_config

_PREFIX = "mcp__teacher__"


def _content(block):
    _require(_object(block).get("type") == "text")
    return _text(block.get("text"))


class _DshTurn(Turn):
    @staticmethod
    def matches_model(target, model):
        return json.loads(target) == ["innograd", model]

    def update(self, event):
        kind = event.get("sessionUpdate")
        if kind == "usage_update":
            return
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            message_id = _text(event.get("messageId"))
            _require(not self.pending and self.message_id in (None, message_id))
            self.message_id = message_id
            text = _content(event.get("content"))
            if kind == "agent_message_chunk":
                self.parts.append(text)
            return
        _require(self.budget is not None and kind in ("tool_call", "tool_call_update"))
        call_id = _text(event.get("toolCallId"))
        if kind == "tool_call":
            from ..teacher_agent.mcp_tools import TOOL_NAMES

            title = _text(event.get("title"))
            if title in TOOL_NAMES and event.get("status") == "in_progress":
                raise RetryablePlannerOutputError(f"函数名不完整，请使用 {_PREFIX}{title} 的完整名称。")
            name = title.removeprefix(_PREFIX)
            _require(title.startswith(_PREFIX) and name in TOOL_NAMES and event.get("status") == "in_progress")
            self.start_tool(call_id, name, _object(event.get("rawInput")))
            return
        _require(call_id in self.pending and event.get("status") in ("completed", "failed"))
        name, _ = self.pending[call_id]
        _require(event.get("title", _PREFIX + name) == _PREFIX + name)
        blocks = event.get("content")
        _require(isinstance(blocks, list) and len(blocks) == 1 and _object(blocks[0]).get("type") == "content")
        text = _content(blocks[0].get("content"))
        failed = event["status"] == "failed"
        details = json.loads(text.removeprefix("Error: ") if failed else text, parse_constant=_reject_constant)
        self.finish_tool(call_id, failed, {"details": details})


def run_dsh(*, base_url, model, api_key, system_prompt, prompt, timeout_seconds, dsh_bin, api,
            mcp_url=None, token=None, control=None, budget=None, verify_receipts=None,
            session_dir=None, session_id=None) -> str:
    validate_config(api, base_url, model, api_key, system_prompt, timeout_seconds,
                    mcp_url, token, budget, verify_receipts)
    servers = []
    if budget is not None:
        servers.append({"name": "teacher", "type": "http", "url": mcp_url,
                        "headers": [{"name": "Authorization", "value": f"Bearer {token}"}]})
        from ..teacher_agent.mcp_tools import TOOL_NAMES

        system_prompt += "\nACP 调用须保留完整命名空间。可调用的函数全名为 " + "、".join(
            _PREFIX + name for name in sorted(TOOL_NAMES)
        )
    binary = shutil.which(dsh_bin)
    if not binary:
        raise PlannerConfigError("找不到 DSH 可执行文件")
    command = [os.path.abspath(binary), "sdk-minimal", "--patch", Path(__file__).with_suffix(".yml")]
    with TemporaryDirectory(prefix="innograd-dsh-") as home:
        env = {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": home, "DSH_HOME": str(session_dir or f"{home}/dsh"),
            "TMPDIR": home, "NODE_OPTIONS": "--max-old-space-size=512", "NO_COLOR": "1",
            "INNOGRAD_URL": base_url, "INNOGRAD_MODEL": model, "INNOGRAD_API": api,
            "INNOGRAD_KEY": api_key, "DSH_SYSTEM_PROMPT": system_prompt,
        }
        cwd = session_dir.parent / "work" if session_dir else home
        return run_acp(command, env, cwd, model, servers, prompt, _DshTurn(budget, control),
                       timeout_seconds, verify_receipts, session_id=session_id)
