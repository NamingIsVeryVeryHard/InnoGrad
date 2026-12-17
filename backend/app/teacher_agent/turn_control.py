from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock

from ..harness.runs import RunJournal, recover
from .contract import ConcurrencyConflictError, RetryablePlannerOutputError, TeacherAgentError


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

    def record_tool(self, name):
        with self.lock:
            self.check()
            self.tools.append(name)
            self.journal.publish(self.status, name)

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
                    self.steering.append(message)
                    self.question += "\n" + message
            return {"status": self.status, "tools": self.tools.copy(), "steering": self.steering.copy()}

    def start(self):
        with self.lock:
            self.check()
            self.status = "running"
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
