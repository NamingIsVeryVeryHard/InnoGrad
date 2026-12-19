"""Run one isolated Pi RPC process per turn."""

import json
import os
import re
import stat
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from pathlib import Path
from shutil import which
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import cast
from uuid import uuid4

from ..review_trace import stage
from .contracts import (
    PlannerConfigError,
    PlannerInvalidOutputError,
    PlannerUnavailableError,
    RetryablePlannerOutputError,
    ToolBudget,
    ToolRegistry,
    TurnControl,
    VerifyReceipts,
)
from .transport import (
    ProcessIO,
    Turn,
    _object,
    _require,
    _text,
    open_process,
    validate_config,
)

_REVIEW_SKILL = Path(__file__).resolve().parents[2] / "skills/submission-review/SKILL.md"
_EXTENSION = Path(__file__).resolve().parents[2] / "skills/teacher-query-planner/extensions/teacher-query-planner.ts"


def _response(event, command):
    _require(event.get("type") == "response" and event.get("command") == command and event.get("id") == command)
    if event.get("success") is False:
        raise PlannerUnavailableError("Pi 请求失败，请检查模型服务和连接配置")
    _require(event.get("success") is True and "error" not in event)
    return _object(event.get("data"))


def _is_review_skill(command: object) -> bool:
    match command:
        case {"source": "skill", "name": "skill:submission-review"}:
            return True
        case _:
            return False


def _is_native_unknown_tool_result(name: str, result: object) -> bool:
    return result == {
        "content": [{"type": "text", "text": f"Tool {name} not found"}],
        "details": {},
    }


class _PiTurn(Turn):
    def __init__(
        self,
        budget: ToolBudget | None,
        control: TurnControl | None,
        registry: ToolRegistry | None,
    ) -> None:
        super().__init__(budget, control, registry)
        self.retries: int
        self.unknown_pending: tuple[str, str] | None = None
        self.unknown_rejected: dict[str, str] = {}

    def _start_unknown_tool(self, call_id: str, name: str, budget: ToolBudget) -> None:
        _require(self.unknown_pending is None and call_id not in self.pending and call_id not in self.finished)
        if self.retries >= budget.max_tool_retries:
            raise PlannerInvalidOutputError("本次查询纠错次数超限")
        self.unknown_pending = (call_id, name)

    def _finish_unknown_tool(self, call_id: str, name: str, event: dict[str, object]) -> None:
        _require(
            self.unknown_pending == (call_id, name)
            and "durationMs" not in event
            and event.get("isError") is True
            and _is_native_unknown_tool_result(name, event.get("result"))
        )
        self.unknown_pending = None
        self.finished.add(call_id)
        self.unknown_rejected[call_id] = name
        self.retries += 1

    def tool_event(self, event: dict[str, object]) -> None:
        call_id = _text(event.get("toolCallId"))
        name = _text(event.get("toolName"))
        if self.unknown_pending is not None:
            _require(event["type"] == "tool_execution_end")
            self._finish_unknown_tool(call_id, name, event)
            return
        if event["type"] == "tool_execution_start":
            args = cast(dict[str, object], _object(event.get("args")))
            if self.registry is not None and self.budget is not None and name not in self.names:
                self._start_unknown_tool(call_id, name, self.budget)
                return
            self.start_tool(call_id, name, args)
            return
        _require(call_id in self.pending and self.pending[call_id][0] == name)
        if event["type"] == "tool_execution_update":
            return
        failed = event.get("isError")
        result = cast(dict[str, object], _object(event.get("result")))
        _require(isinstance(failed, bool) and result.get("isError", failed) is failed)
        self.finish_tool(call_id, failed is True, result)

    def answer(self, messages, model, pending_steers):
        _require(isinstance(messages, list) and messages and not self.pending and not self.unknown_pending)
        users = []
        for message in messages:
            role = _object(message).get("role")
            if role == "assistant":
                _require(message.get("provider") == "innograd" and message.get("model") == model)
            elif role == "user":
                content = message.get("content")
                _require(isinstance(content, list))
                users.append(content)
            elif role == "toolResult":
                tool_message = cast(dict[str, object], message)
                call_id = _text(tool_message.get("toolCallId"))
                name = _text(tool_message.get("toolName"))
                _require(call_id in self.finished)
                if call_id in self.unknown_rejected:
                    _require(
                        self.unknown_rejected[call_id] == name
                        and "durationMs" not in tool_message
                        and tool_message.get("isError") is True
                        and _is_native_unknown_tool_result(
                            name, {"content": tool_message.get("content"), "details": tool_message.get("details")}
                        )
                    )
                else:
                    _require(name in self.names)
        if self.control:
            # A queued steer is delivered only when Pi includes it after the original user message.
            if not pending_steers:
                for content in users[1:]:
                    self.control.delivered_message([part for part in content if _object(part).get("type") == "text"])
            self.control.settled()
        final = messages[-1]
        _require(final.get("role") == "assistant")
        reason = final.get("stopReason")
        if reason in ("error", "aborted"):
            message = cast(dict[str, object], final).get("errorMessage")
            if self.registry is None and isinstance(message, str) and re.match(
                r"^(?:HTTP )?(?:400|401|403|404|422)\b", message
            ):
                raise PlannerConfigError("Pi 模型服务拒绝审核配置")
            raise PlannerUnavailableError("Pi 模型请求失败或已取消")
        if reason == "length":
            raise PlannerInvalidOutputError("模型回答达到长度上限，未能完成")
        _require(reason == "stop")
        blocks = final.get("content")
        _require(isinstance(blocks, list))
        parts = []
        for block in blocks:
            kind = _object(block).get("type")
            _require(kind in ("text", "thinking"))
            if kind == "text":
                text = block.get("text")
                _require(isinstance(text, str))
                parts.append(text)
        answer = "".join(parts).strip()
        _require(answer and len(answer.encode()) <= 1024 * 1024)
        return answer

    def run(self, io: ProcessIO, model: str, prompt: str, *, review_skill: bool = False) -> str:
        stage("pi_handshake")
        io.send({"id": "get_state", "type": "get_state"})
        target = _object(_response(io.read(), "get_state").get("model"))
        _require(target.get("provider") == "innograd" and target.get("id") == model)
        if review_skill:
            stage("pi_skill")
            io.send({"id": "get_commands", "type": "get_commands"})
            response = cast(dict[str, object], _response(io.read(), "get_commands"))
            commands = response.get("commands")
            if not isinstance(commands, list) or not any(
                _is_review_skill(item) for item in cast(list[object], commands)
            ):
                raise PlannerConfigError("Pi 未加载材料审核技能")
            prompt = "/skill:submission-review " + prompt
        io.send({"id": "prompt", "type": "prompt", "message": prompt})
        _require(_response(io.read(), "prompt").get("disposition") == "started")
        _require(io.read().get("type") == "agent_start")
        stage("pi_response")
        steering = set()

        def steer() -> None:
            if self.control is None:
                return
            for message in self.control.drain():
                seq = str(uuid4())
                steering.add(seq)
                io.send({"id": seq, "type": "steer", "message": message})

        while True:
            try:
                event = io.read(steer if self.control else None)
            except PlannerUnavailableError:
                _require(self.unknown_pending is None)
                raise
            kind = event.get("type")
            _require(self.unknown_pending is None or kind in ("response", "tool_execution_end"))
            if kind == "response":
                seq = _text(event.get("id"))
                _require(seq in steering and event.get("command") == "steer")
                if (event.get("success") is not True or "error" in event
                        or _object(event.get("data")).get("disposition") != "queued"):
                    raise RetryablePlannerOutputError("追加指令尚未送达，请按最新完整问题查询。")
                steering.remove(seq)
            elif kind in ("tool_execution_start", "tool_execution_update", "tool_execution_end"):
                self.tool_event(event)
            elif kind == "message_update" and self.control:
                update = cast(dict[str, object], _object(event.get("assistantMessageEvent")))
                if update.get("type") == "thinking_delta":
                    self.control.reasoning()
                elif update.get("type") == "text_delta" and isinstance(delta := update.get("delta"), str):
                    self.control.stream_text(delta)
            elif kind == "message_start" and self.control:
                if _object(event.get("message")).get("role") == "assistant":
                    self.control.begin_message()
            elif kind == "agent_end":
                answer = self.answer(event.get("messages"), model, steering)
                settled = cast(dict[str, object], io.read())
                _require(settled.get("type") == "agent_settled" and not io.buffer)
                if settled.get("aborted") is True:
                    raise PlannerUnavailableError("Pi 模型请求已取消")
                _require(settled.get("aborted") is False)
                return answer
            else:
                _require(kind in ("turn_start", "turn_end", "message_start", "message_update",
                                  "message_end", "queue_update"))


@contextmanager
def _session_grant(directory, grant_file, token):
    root = Path(directory)
    if not root.is_absolute():
        raise PlannerConfigError("请配置教师查询授权专用绝对目录")
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise PlannerConfigError("教师查询授权目录必须为服务账户私有")
        target = root / grant_file
        with NamedTemporaryFile(dir=root) as staging:
            value = token() if callable(token) else token
            staging.write(value.encode("ascii"))
            staging.flush()
            os.link(staging.name, target)
    except (OSError, UnicodeError):
        raise PlannerConfigError("无法创建本次教师查询授权") from None
    try:
        yield
    finally:
        target.unlink(missing_ok=True)


def run_pi(
    *, base_url: str, model: str, api_key: str, system_prompt: str, prompt: str, timeout_seconds: float,
    pi_bin: str, api: str, mcp_url: str | None = None, token: str | Callable[[], str] | None = None,
    control: TurnControl | None = None, budget: ToolBudget | None = None,
    verify_receipts: VerifyReceipts | None = None, registry: ToolRegistry | None = None,
    grants: str | None = None, session_dir: Path | None = None, review_skill: bool = False,
) -> str:
    validate_config(api, base_url, model, api_key, system_prompt, timeout_seconds,
                    mcp_url, token, budget, verify_receipts, registry)
    executable = which(pi_bin)
    if not executable:
        raise PlannerConfigError("找不到 Pi 可执行文件")
    with TemporaryDirectory(prefix="innograd-pi-") as directory:
        root = Path(directory)
        agent = root / "agent"
        agent.mkdir()
        if registry is None:
            (agent / "settings.json").write_text(json.dumps({"retry": {"enabled": False}}))
        if session_dir is None:
            work = root / "work"
            work.mkdir()
            session = ["--no-session"]
        else:
            work = session_dir.parent / "work"
            session = ["--session", str(session_dir / "session.jsonl")]
        env = {
            "PATH": str(Path(which("node") or executable).absolute().parent),
            "HOME": str(root), "TMPDIR": str(root), "PI_CODING_AGENT_DIR": str(agent),
            "PI_SKIP_VERSION_CHECK": "1", "PI_OFFLINE": "1", "AI_API_KEY": api_key,
        }
        extension = Path(__file__).with_name("pi_no_tools.mjs")
        grant = nullcontext()
        if registry is not None and mcp_url is not None:
            extension = _EXTENSION
            grants = str(grants or root / "grants")
            grant_file = f"{uuid4()}.jsonl"
            grant = _session_grant(grants, grant_file, token)
            (agent / "tools.json").write_text(json.dumps(registry.descriptions, ensure_ascii=False), encoding="utf-8")
            env.update(TEACHER_AGENT_GRANT_DIR=grants, TEACHER_AGENT_GRANT_FILE=grant_file,
                       TEACHER_AGENT_MCP_URL=mcp_url)
        provider = {"baseUrl": base_url, "api": api, "apiKey": "$AI_API_KEY", "models": [{"id": model}]}
        (agent / "models.json").write_text(json.dumps({"providers": {"innograd": provider}}))
        command = [
            str(Path(executable).resolve()), "--mode", "rpc", *session, "--provider", "innograd",
            "--model", model, "--system-prompt", system_prompt, "--thinking", "off", "--no-extensions",
            "--no-builtin-tools", "--no-mcp", "--no-context-files", "--no-prompt-templates", "--no-themes",
            "--no-skills", "-e", str(extension),
        ]
        if review_skill:
            # Disable ambient discovery and expose only the bundled review skill.
            skill = root / "submission-review" / "SKILL.md"
            try:
                skill.parent.mkdir()
                skill.write_bytes(_REVIEW_SKILL.read_bytes())
            except OSError as exc:
                raise PlannerConfigError("无法读取材料审核技能") from exc
            command.extend(["--skill", str(skill)])
        turn = _PiTurn(budget, control, registry)
        with grant, open_process(command, env, work, timeout_seconds, control) as io:
            answer = turn.run(io, model, prompt, review_skill=review_skill)
        if verify_receipts is not None:
            verify_receipts(turn.receipts)
        return answer
