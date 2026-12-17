import json
import math
import os
import select
import signal
import subprocess
import time
from contextlib import contextmanager, suppress

from ..teacher_agent.contract import (
    PlannerConfigError, PlannerInvalidOutputError, PlannerUnavailableError,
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


def _text(value):
    _require(isinstance(value, str) and value)
    return value


def validate_config(api, base_url, model, api_key, system_prompt, timeout_seconds,
                    mcp_url, token, budget, verify_receipts):
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise PlannerConfigError("超时配置无效")
    if api not in ("openai-completions", "openai-responses", "anthropic-messages") or not all(
        isinstance(value, str) and value.strip() for value in (model, base_url, api_key, system_prompt)
    ):
        raise PlannerConfigError("模型配置无效")
    if any(value is not None for value in (mcp_url, token, budget, verify_receipts)):
        if not (mcp_url and token and budget and callable(verify_receipts)):
            raise PlannerConfigError("教师工具授权或回执校验配置不完整")


class Turn:
    def __init__(self, budget, control):
        self.budget = budget
        self.control = control
        self.pending = {}
        self.finished = set()
        self.runs = set()
        self.receipts = []
        self.retries = 0
        self.message_id = None
        self.parts = []

    def start_tool(self, call_id, name, arguments):
        from ..teacher_agent.mcp_tools import TOOL_NAMES

        _require(self.budget is not None and name in TOOL_NAMES)
        _require(call_id not in self.pending and call_id not in self.finished)
        if len(self.runs) + len(self.pending) >= self.budget.max_queries:
            raise PlannerInvalidOutputError("本次查询次数超限")
        self.pending[call_id] = name, arguments
        self.parts.clear()
        self.message_id = None
        if self.control:
            self.control.record_tool(call_id, name)

    def finish_tool(self, call_id, failed, result):
        from ..teacher_agent.mcp_tools import parse_tool
        from ..teacher_agent.planner import _tool_outcome

        name, arguments = self.pending.pop(call_id)
        self.finished.add(call_id)
        outcome = _tool_outcome({"isError": failed, "result": result}, name, self.runs)
        if outcome == "retry":
            self.retries += 1
            if self.retries > self.budget.max_tool_retries:
                raise PlannerInvalidOutputError("本次查询纠错次数超限")
            if self.control:
                self.control.finish_tool(call_id, "retry")
            return
        try:
            parse_tool(name, arguments)
        except ValueError:
            raise PlannerInvalidOutputError("查询回执的工具参数无效") from None
        if outcome == "query":
            self.receipts.append(result["details"])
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

    def read(self, on_wait=None):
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

    def send(self, packet):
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
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        raise PlannerUnavailableError("Agent 进程或连接不可用") from None
    except (ValueError, RecursionError):
        raise PlannerInvalidOutputError(_INVALID) from None
    if control:
        control.check()
