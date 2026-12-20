import json
import math
import os
import select
import signal
import subprocess
import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import cast

from .contracts import (
    PlannerConfigError,
    PlannerInvalidOutputError,
    PlannerUnavailableError,
    ToolBudget,
    ToolRegistry,
    TurnControl,
    VerifyReceipts,
)

_INVALID = "代理返回了无效的执行事件"
_MAX_OUTPUT = 8 * 1024 * 1024


def _require(valid):
    if not valid:
        raise PlannerInvalidOutputError(_INVALID)


def _reject_constant(_):
    raise ValueError("不允许非有限数值")


def _object(value):
    _require(isinstance(value, dict))
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise PlannerInvalidOutputError(_INVALID)
    return value


def validate_config(api: str, base_url: object, model: object, api_key: object, system_prompt: object, timeout_seconds: float,
                    mcp_url: str | None, token: str | Callable[[], str] | None, budget: ToolBudget | None,
                    verify_receipts: VerifyReceipts | None, registry: ToolRegistry | None) -> None:
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise PlannerConfigError("超时配置无效")
    if api not in ("openai-completions", "openai-responses", "anthropic-messages") or not all(
        isinstance(value, str) and value.strip() for value in (model, base_url, api_key, system_prompt)
    ):
        raise PlannerConfigError("模型配置无效")
    if any(value is not None for value in (mcp_url, token, budget, verify_receipts, registry)):
        if not (mcp_url and token and budget and callable(verify_receipts) and registry and registry.descriptions):
            raise PlannerConfigError("教师工具授权或回执校验配置不完整")


class Turn:
    def __init__(self, budget: ToolBudget | None, control: TurnControl | None, registry: ToolRegistry | None) -> None:
        self.registry = registry
        self.names: frozenset[str] = registry.names if registry else frozenset()
        self.budget = budget
        self.control = control
        self.pending: dict[str, tuple[str, dict[str, object]]] = {}
        self.finished: set[str] = set()
        self.runs: set[str] = set()
        self.receipts: list[dict[str, object]] = []
        self.retries = 0
        self.message_id = None
        self.parts = []

    def start_tool(self, call_id: str, name: str, arguments: dict[str, object]) -> None:
        if self.budget is None or name not in self.names:
            raise PlannerInvalidOutputError(_INVALID)
        _require(call_id not in self.pending and call_id not in self.finished)
        if len(self.runs) + len(self.pending) >= self.budget.max_queries:
            raise PlannerInvalidOutputError("本次查询次数超限")
        self.pending[call_id] = name, arguments
        self.parts.clear()
        self.message_id = None
        if self.control:
            self.control.record_tool(call_id, name)

    def finish_tool(self, call_id: str, failed: bool, result: dict[str, object]) -> None:
        if self.registry is None or self.budget is None:
            raise PlannerInvalidOutputError(_INVALID)
        name, arguments = self.pending.pop(call_id)
        self.finished.add(call_id)
        outcome = self.registry.validate(name, arguments, failed, result, self.runs)
        if outcome == "retry":
            self.retries += 1
            if self.retries > self.budget.max_tool_retries:
                raise PlannerInvalidOutputError("本次查询纠错次数超限")
            if self.control:
                self.control.finish_tool(call_id, "retry")
            return
        if outcome == "query":
            self.receipts.append(cast(dict[str, object], result["details"]))
        if self.control:
            self.control.finish_tool(call_id, "completed" if outcome == "query" else outcome, self.receipts)


class ProcessIO:
    def __init__(self, process, deadline, control):
        self.stdin, self.stdout = process.stdin, process.stdout
        self.deadline = deadline
        self.control = control
        self.buffer = bytearray()
        self.remaining = _MAX_OUTPUT
        os.set_blocking(self.stdin.fileno(), False)

    def _wait(self, *, writing=False, on_wait=None):
        poll = select.poll()
        poll.register(self.stdin if writing else self.stdout, select.POLLOUT if writing else select.POLLIN)
        while True:
            if self.control:
                self.control.check()
            if on_wait:
                on_wait()
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise PlannerUnavailableError("Agent 服务超时", retry_after_seconds=1)
            if poll.poll(min(100, math.ceil(left * 1000))):
                return

    def read(self, on_wait: Callable[[], None] | None = None):
        while (end := self.buffer.find(b"\n")) < 0:
            self._wait(on_wait=on_wait)
            chunk = os.read(self.stdout.fileno(), 65536)
            if not chunk:
                raise PlannerUnavailableError("Agent 连接提前结束")
            self.remaining -= len(chunk)
            _require(self.remaining >= 0)
            self.buffer.extend(chunk)
        event = _object(json.loads(self.buffer[:end].decode("utf-8"), parse_constant=_reject_constant))
        del self.buffer[:end + 1]
        return event

    def send(self, packet: dict[str, object]) -> None:
        data = memoryview((json.dumps(packet, ensure_ascii=False) + "\n").encode())
        while data:
            self._wait(writing=True)
            data = data[os.write(self.stdin.fileno(), data):]


@contextmanager
def open_process(command, env, home, timeout_seconds, control):
    if control:
        control.check()
    deadline = time.monotonic() + timeout_seconds
    try:
        with subprocess.Popen(command, env=env, cwd=home, start_new_session=True, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                yield ProcessIO(process, deadline, control)
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    if process.poll() is None:
                        raise
    except OSError:
        raise PlannerUnavailableError("Agent 进程或连接不可用") from None
    except (ValueError, RecursionError):
        raise PlannerInvalidOutputError(_INVALID) from None
    if control:
        control.check()
