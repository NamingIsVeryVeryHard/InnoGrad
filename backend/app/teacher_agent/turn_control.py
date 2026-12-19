from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock

from ..harness.runs import RunJournal, recover
from .answer import _preview_result, binding_options, preview_surface, preview_text
from .native_ui import TeacherStream
from .contract import ResultEnvelope, ConcurrencyConflictError, RetryablePlannerOutputError, TeacherAgentError


class TurnCancelled(TeacherAgentError):
    status_code = 409
    code = "TURN_CANCELLED"


class TurnControl:
    def __init__(self, key, digest, question, journal):
        self.journal = journal
        self.session_key = (*key[:2], digest)
        self.question = question
        self.cancelled = Event()
        self.lock = Lock()
        self.status = "waiting"
        self.tools = []
        self.steering = []
        self.sent = 0
        self.delivered = 0
        self.pending = {}
        self.phase = "thinking"
        self.deltas: list[str] = []
        self.compiler: TeacherStream | None = None
        self.length = 0
        self.results: list[ResultEnvelope] = []
        self.resolve_results = None

    def _reset(self, phase: str) -> None:
        self.phase = phase
        self.deltas.clear()
        self.compiler = None
        self.length = 0

    def begin_message(self):
        with self.lock:
            if self.phase != "revising":
                self._reset("thinking")

    def reasoning(self):
        with self.lock:
            if self.phase == "thinking" and not self.pending:
                self.phase = "reasoning"

    def stream_text(self, delta: str) -> None:
        with self.lock:
            if self.cancelled.is_set() or self.pending or not delta:
                return
            self.phase = "writing"
            self.length += len(delta)
            if self.length <= 65536:
                self.deltas.append(delta)
                if self.compiler:
                    self.compiler.feed(delta)
                else:
                    prefix = "".join(self.deltas).lstrip()
                    if prefix and not prefix.startswith(("{", "`")):
                        self.compiler = TeacherStream(self.results)
                        self.compiler.feed(prefix)
            else:
                self.deltas.clear()

    def preview(self) -> dict[str, object] | None:
        with self.lock:
            if self.status not in ("waiting", "running"):
                return None
            if self.compiler and self.compiler.messages:
                bindings = [
                    _preview_result(result, set(binding_options(result)["fields"]),
                                    {m.key for m in result.summary.metrics}, True)
                    for result in self.results if result.summary
                ]
                return {"phase": self.phase, "text": "", "surface": {
                    "messages": self.compiler.messages.copy(), "bindings": bindings,
                }}
            phase, text, results = self.phase, "".join(self.deltas), self.results
        preview: dict[str, object] = {"phase": phase, "text": preview_text(text, results) if text else ""}
        if text and (surface := preview_surface(text, results)):
            preview["surface"] = surface
        return preview

    def record_tool(self, call_id, name):
        with self.lock:
            self.check()
            self._reset("querying")
            self.pending[call_id] = len(self.tools)
            self.tools.append(name)
            self.journal.publish(self.status, name)

    def finish_tool(self, call_id, outcome, receipts=None):
        with self.lock:
            self.check()
            if outcome == "completed" and self.resolve_results:
                self.results = self.resolve_results(receipts)
            index = self.pending.pop(call_id)
            self.journal.publish(self.status, completed=(index, outcome))
            if not self.pending:
                self._reset("thinking")

    def revising(self):
        with self.lock:
            self.check()
            self._reset("revising")

    def check(self):
        if self.cancelled.is_set():
            raise TurnCancelled("本轮已停止")

    def update(self, action=None, message=None):
        with self.lock:
            if action:
                if self.status not in ("waiting", "running"):
                    raise ConcurrencyConflictError("本轮已结束或正在停止")
                if action == "stop":
                    self.cancelled.set()
                    self.status = "stopping"
                    self.journal.publish("stopping")
                elif action == "steer":
                    if not self.journal.can_steer or self.status != "running":
                        raise ConcurrencyConflictError("本轮暂时无法追加指令")
                    if len(self.steering) >= 8 or len(self.question) + len(message) + 1 > 2000:
                        raise TeacherAgentError("本轮追加内容已达上限，请在下一轮继续")
                    self._reset("querying" if self.pending else "thinking")
                    self.steering.append(message)
                    self.question += "\n" + message
            return {"status": self.status, "tools": self.tools.copy(), "steering": self.steering.copy()}

    def start(self):
        with self.lock:
            self.check()
            self.status = "running"
            self._reset("thinking")
            self.results = []
            self.pending.clear()
            self.journal.publish(self.status)
            self.sent = self.delivered = len(self.steering)
            return self.question

    def drain(self):
        with self.lock:
            messages = self.steering[self.sent:]
            self.sent = len(self.steering)
            return messages

    def delivered_message(self, parts):
        with self.lock:
            if self.delivered < self.sent and any(
                p.get("text") == self.steering[self.delivered] for p in parts if isinstance(p, dict)
            ):
                self.delivered += 1

    def settled(self):
        with self.lock:
            self.check()
            self.status = "waiting"
            self.phase = "verifying"
            if self.delivered != len(self.steering):
                raise RetryablePlannerOutputError("追加指令尚未送达，请按最新完整问题查询。")

    @contextmanager
    def committing(self):
        with self.lock:
            self.check()
            yield
            self.status = "finished"


current_turn = ContextVar("teacher_turn", default=None)


class ActiveTurns:
    def __init__(self, sessions):
        self.sessions = sessions
        self.entries = {}
        self.lock = Lock()

    @contextmanager
    def register(self, key, digest, question, runtime):
        with self.lock:
            if key in self.entries:
                raise ConcurrencyConflictError("该请求正在执行")
            journal = RunJournal(self.sessions, key, digest, runtime)
            control = TurnControl(key, digest, question, journal)
            self.entries[key] = control
        token = current_turn.set(control)
        try:
            yield control
        except Exception as exc:
            journal.publish("cancelled" if isinstance(exc, TurnCancelled) else "failed")
            raise
        finally:
            current_turn.reset(token)
            with self.lock:
                self.entries.pop(key)

    def preview(self, key, owner):
        with self.lock:
            control = self.entries.get(key)
        if control and control.journal.owner == owner:
            return control.preview()

    def heartbeat(self):
        with self.lock:
            owners = [control.journal.owner for control in self.entries.values()]
        recover(self.sessions, owners)

    def update(self, key, action=None, message=None):
        with self.lock:
            control = self.entries.get(key)
        if not control:
            if action:
                raise ConcurrencyConflictError("本轮未启动或已经结束")
            return {"status": "finished", "tools": [], "steering": []}
        return control.update(action, message)
