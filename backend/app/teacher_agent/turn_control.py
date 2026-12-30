from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock
from time import monotonic

from sqlalchemy.orm import Session, sessionmaker

from ..db import AgentRun, now
from ..harness.runs import RunJournal, RunKey, recover, remote_control
from .answer import _preview_result, binding_options, preview_surface, preview_text
from .native_ui import TeacherStream
from .contract import ResultEnvelope, ConcurrencyConflictError, RetryablePlannerOutputError, TeacherAgentError


class TurnCancelled(TeacherAgentError):
    status_code = 409
    code = "TURN_CANCELLED"


class TurnControl:
    def __init__(self, key: RunKey, digest: str, question: str, journal: RunJournal) -> None:
        self.journal = journal
        self.session_key = (*key[:2], digest)
        self.question = question
        self.cancelled = Event()
        self.lock = Lock()
        self.status = "waiting"
        self.tools: list[str] = []
        self.steering = list(journal.steering)
        self.next_check = 0.0
        if self.steering:
            self.question = "\n".join([question, *self.steering])
        self.sent = 0
        self.delivered = 0
        self.pending: dict[str, int] = {}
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

    def record_tool(self, call_id: str, name: str) -> None:
        with self.lock:
            self.check()
            self._reset("querying")
            self.pending[call_id] = len(self.tools)
            self.tools.append(name)
            self.journal.publish(self.status, name)

    def finish_tool(self, call_id: str, outcome: str, receipts: list[dict[str, object]] | None = None) -> None:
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

    def check(self) -> None:
        if self.journal.claimed and monotonic() >= self.next_check:
            self.next_check = monotonic() + 0.1
            with self.journal.sessions() as session:
                row = session.get(AgentRun, self.journal.key)
                if (not row or row.owner != self.journal.owner or row.status not in ("waiting", "running")
                        or not row.lease_until or row.lease_until <= now()):
                    self.cancelled.set()
                elif row.steering:
                    for message in row.steering[len(self.steering):]:
                        self.question += "\n" + message
                        self.steering.append(message)
                    self.journal.steering = self.steering.copy()
        if self.cancelled.is_set():
            raise TurnCancelled("本轮已停止")

    def update(self, action: str | None = None, message: str | None = None) -> dict[str, object]:
        with self.lock:
            if action:
                if self.status not in ("waiting", "running"):
                    raise ConcurrencyConflictError("本轮已结束或正在停止")
                if action == "stop":
                    self.cancelled.set()
                    self.status = "stopping"
                    self.journal.publish("stopping")
                elif action == "steer" and message:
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

    def settled(self) -> None:
        with self.lock:
            self.next_check = 0.0
            self.check()
            self.status = "waiting"
            self.phase = "verifying"
            if self.delivered != len(self.steering):
                raise RetryablePlannerOutputError("追加指令尚未送达，请按最新完整问题查询。")

    @contextmanager
    def committing(self) -> Generator[None]:
        with self.lock:
            self.check()
            if self.delivered != len(self.steering):
                raise RetryablePlannerOutputError("追加指令尚未送达，请按最新完整问题查询。")
            yield
            self.status = "finished"


current_turn = ContextVar("teacher_turn", default=None)


class ActiveTurns:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        self.entries: dict[RunKey, TurnControl] = {}
        self.lock = Lock()

    @contextmanager
    def register(self, key: RunKey, digest: str, question: str, runtime: str, *, claimed: AgentRun | None = None) -> Generator[TurnControl]:
        with self.lock:
            if key in self.entries:
                raise ConcurrencyConflictError("该请求正在执行")
            journal = RunJournal(self.sessions, key, digest, runtime, claimed=claimed)
            control = TurnControl(key, digest, question, journal)
            self.entries[key] = control
        token = current_turn.set(control)
        try:
            yield control
        except Exception as exc:
            if claimed is None:
                journal.publish("cancelled" if isinstance(exc, TurnCancelled) else "failed")
            raise
        finally:
            current_turn.reset(token)
            with self.lock:
                self.entries.pop(key)

    def preview(self, key: RunKey, owner: str) -> dict[str, object] | None:
        with self.lock:
            control = self.entries.get(key)
        if control and control.journal.owner == owner:
            return control.preview()

    def heartbeat(self) -> None:
        with self.lock:
            owners = [control.journal.owner for control in self.entries.values()]
        recover(self.sessions, owners)

    def update(self, key: RunKey, action: str | None = None, message: str | None = None) -> dict[str, object]:
        with self.lock:
            control = self.entries.get(key)
        if not control:
            return remote_control(self.sessions, key, action, message)
        return control.update(action, message)
