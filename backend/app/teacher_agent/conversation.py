"""Teacher query conversations, recorded results, and per-turn grants."""

import hashlib
import hmac
import json
import os
import secrets
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from threading import Lock
from time import monotonic
from typing import Protocol
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..db import Audit, Idempotency, QueryConversation, QueryRun, User, now, uid
from ..harness.memory import load_preferences
from ..harness.runs import snapshot
from ..harness.native import NativeSession, read_turn
from .answer import AnswerBindingError, binding_options, history_answer, parse_answer, validate_bindings
from .contract import (
    AgentAnswer, ClarificationPrompt, ConcurrencyConflictError,
    ConversationDetail, ConversationSummary, ForbiddenRoleError, IdempotencyConflictError,
    MCP_QUERY_TOOL, PlannerConfigError, PlannerInvalidOutputError, PlannerUnavailableError, QuerySpec,
    ResourceNotFoundError, ResultEnvelope, RetryablePlannerOutputError, RetryableToolInputError,
    TeacherAgentError, TurnBudget, TurnResponse, TurnTimelineItem, apply_patch, validate_query_spec,
)
from .planner import PlanRequest, build_planner
from .turn_control import ActiveTurns, current_turn
from .mcp_tools import TOOLS, parse_tool, turn_tool_view
from .privacy import (
    SELECTED_STUDENT, applied_query_view, has_free_text, planner_view, prepare_question, resolve_agent_spec, resolve_subjects,
    student_ids, with_subject,
)
from .queries import materialize, roster, student_clarification
from .query_runs import owned_record, query_notice, query_scope, record_run, save_result


@dataclass
class ActiveTurnGrant:
    teacher_id: str
    conversation_id: str
    turn_id: str
    version: int
    scope_digest: str
    selected: list[str]
    budget: TurnBudget
    calls: list[dict] = field(default_factory=list)
    call_ids: list[str] = field(default_factory=list)
    tool_failures: int = 0
    clarification_subjects: list[str] | None = None
    selection_query: QuerySpec | None = None
    role: str = "teacher"

    @property
    def query_count(self) -> int:
        return len(self.calls)


class TurnGrantStore(Protocol):
    def issue(self, key: str, grant: ActiveTurnGrant) -> None: ...

    def claim(self, key: str) -> AbstractContextManager[ActiveTurnGrant]: ...

    def finalize(self, key: str) -> AbstractContextManager[ActiveTurnGrant]: ...

    def revoke(self, key: str) -> None: ...


@dataclass
class _GrantEntry:
    grant: ActiveTurnGrant
    expires_at: float
    lock: Lock = field(default_factory=Lock)
    accepting: bool = True


_SINGLE_WORKER = "教师查询的内存授权仅支持单个 API worker"
_GRANT_ENDED = "本轮查询授权已结束"


def _check_single_worker():
    options = sys.argv[1:]
    configured = [os.getenv("WEB_CONCURRENCY", "1")]
    configured.extend(options[index + 1] for index, value in enumerate(options[:-1]) if value == "--workers")
    configured.extend(value.split("=", 1)[1] for value in options if value.startswith("--workers="))
    try:
        if any(int(value) != 1 for value in configured):
            raise ValueError
    except ValueError:
        raise PlannerConfigError(_SINGLE_WORKER) from None


class InMemoryTurnGrantStore:
    def __init__(self, *, clock: Callable[[], float] = monotonic, ttl_seconds: float | None = None):
        self._pid = os.getpid()
        self._clock = clock
        self._ttl = ttl_seconds
        self._index = Lock()
        self._by_key: dict[str, _GrantEntry] = {}
        self._by_conversation: dict[str, str] = {}

    def _check_process(self):
        _check_single_worker()
        if os.getpid() != self._pid:
            raise PlannerConfigError(_SINGLE_WORKER)

    def issue(self, key, grant):
        self._check_process()
        while True:
            with self._index:
                if key in self._by_key:
                    raise ConcurrencyConflictError("当前对话正在处理另一轮查询")
                previous_key = self._by_conversation.get(grant.conversation_id)
                if previous_key is None:
                    self._register(key, grant)
                    return
                entry = self._by_key[previous_key]
                if self._clock() < entry.expires_at:
                    raise ConcurrencyConflictError("当前对话正在处理另一轮查询")
            with entry.lock, self._index:
                if self._by_key.get(previous_key) is entry:
                    if key in self._by_key:
                        raise ConcurrencyConflictError("当前对话正在处理另一轮查询")
                    entry.accepting = False
                    del self._by_key[previous_key]
                    self._register(key, grant)
                    return

    def _register(self, key, grant):
        ttl = self._ttl if self._ttl is not None else int(os.getenv("TEACHER_AGENT_TIMEOUT_SECONDS", "120"))
        self._by_key[key] = _GrantEntry(deepcopy(grant), self._clock() + ttl)
        self._by_conversation[grant.conversation_id] = key

    def _lookup(self, key):
        self._check_process()
        with self._index:
            return self._by_key.get(key)

    @contextmanager
    def claim(self, key):
        entry = self._lookup(key)
        if entry is None:
            raise ResourceNotFoundError(_GRANT_ENDED)
        with entry.lock:
            if not entry.accepting or self._clock() >= entry.expires_at:
                raise ResourceNotFoundError(_GRANT_ENDED)
            grant = deepcopy(entry.grant)
            yield grant
            entry.grant = deepcopy(grant)

    @contextmanager
    def finalize(self, key):
        entry = self._lookup(key)
        if entry is None:
            raise ResourceNotFoundError(_GRANT_ENDED)
        with entry.lock:
            if not entry.accepting:
                raise ResourceNotFoundError(_GRANT_ENDED)
            entry.accepting = False
            yield deepcopy(entry.grant)

    def revoke(self, key):
        entry = self._lookup(key)
        if entry is None:
            return
        with entry.lock, self._index:
            if self._by_key.get(key) is entry:
                entry.accepting = False
                del self._by_key[key]
                del self._by_conversation[entry.grant.conversation_id]


@dataclass(frozen=True)
class ActorContext:
    user_id: str
    role: str
    name: str = ""

    @classmethod
    def from_user(cls, user):
        if not user or not user.enabled or user.role not in ("teacher", "manager"):
            raise ForbiddenRoleError("仅导师或管理教师可使用对话查询")
        return cls(user.id, user.role, user.name)


def _user(session, actor):
    user = session.get(User, actor.user_id)
    ActorContext.from_user(user)
    return user


def _stored_view(raw, scope, original_digest):
    if raw is None:
        return None
    try:
        spec = validate_query_spec(raw)
    except ValidationError as error:
        raise ResourceNotFoundError("历史查询条件已失效，请重新设置筛选") from error
    ids, digest = scope
    if digest == original_digest:
        return spec
    if has_free_text(spec):
        raise ResourceNotFoundError("查询范围已变更，请重新设置筛选")
    selected = student_ids(spec)
    if selected and not set(selected) <= ids:
        raise ResourceNotFoundError("查询范围已变更，请重新设置筛选")
    return spec


def _summary(conversation):
    return ConversationSummary.model_validate(conversation, from_attributes=True)


def _request_record(actor, operation, key, body):
    if not key or len(key) > 100:
        raise TeacherAgentError("必须提供长度不超过 100 的 Idempotency-Key")
    payload = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return dict(user_id=actor.user_id, operation=operation, key=key,
                request_hash=hashlib.sha256(payload.encode()).hexdigest())


def _receipt(session, record):
    receipt = session.scalar(select(Idempotency).where(
        Idempotency.user_id == record["user_id"], Idempotency.operation == record["operation"],
        Idempotency.key == record["key"]))
    if receipt and receipt.request_hash != record["request_hash"]:
        raise IdempotencyConflictError("幂等键已用于其他内容")
    return receipt


def _notice(status, message=None):
    if status == "chat_reply":
        return ResultEnvelope(status="chat_reply")
    if message and status in ("clarification_needed", "unsupported_domain"):
        return ResultEnvelope(status=status, clarification=ClarificationPrompt(message=message))
    return query_notice(status)


_CANDIDATE_KEY = os.getenv("TEACHER_AGENT_CANDIDATE_KEY", "").encode() or secrets.token_bytes(32)


@dataclass(frozen=True)
class StoredTurn:
    id: str
    turn_index: int
    input_mode: str
    user_message: str
    resolved_query_spec: dict | None
    planner_trace: dict
    status: str
    run_ids: list[str]
    created_at: str
    assistant_message: str | None = None
    clarification_message: str | None = None
    candidate_tokens: list[str] | None = None
    selection_query: dict | None = None
    answer: dict | None = None
    answer_error: str | None = None

    @classmethod
    def load(cls, raw):
        return cls(**{key: value for key, value in raw.items() if key != "visual"})

    def candidate_token(self, student_id):
        return hmac.new(_CANDIDATE_KEY, f"{self.id}:{student_id}".encode(), hashlib.sha256).hexdigest()


def _stored_notice(session, turn, scope):
    if turn.candidate_tokens:
        tokens = set(turn.candidate_tokens)
        visible = {student for student in scope[0] if turn.candidate_token(student) in tokens}
        if visible:
            prompt = student_clarification(session, visible)
            if turn.selection_query:
                selection = validate_query_spec(turn.selection_query)
                if turn.planner_trace.get("scope") == scope[1] or not has_free_text(selection):
                    prompt = prompt.model_copy(update={"selection_query": selection})
            return ResultEnvelope(status="clarification_needed", clarification=prompt)
        return query_notice("clarification_needed")
    if not turn.run_ids or turn.status in ("clarification_needed", "unsupported_domain"):
        return _notice(turn.status, turn.clarification_message)
    return None


def _timeline(turn, spec=None, *, revoked=False, clarification=None, results=None):
    answer, error = None, None if revoked else turn.answer_error
    if not revoked and turn.answer:
        try:
            answer = AgentAnswer.model_validate(turn.answer, strict=True)
            if results is not None:
                validate_bindings(answer, results)
        except ValueError:
            answer = None
            error = "原展示无法恢复，可查看本轮保存的结果。"
    run_ids = [] if revoked else turn.run_ids
    status = "succeeded" if turn.status == "chat_reply" else turn.status
    return TurnTimelineItem(id=turn.id, turn_index=turn.turn_index, input_mode=turn.input_mode,
                            user_message="当时的查询范围已变更" if revoked else turn.user_message,
                            resolved_query=spec, status=status, run_id=run_ids[-1] if run_ids else None,
                            access_revoked=revoked, clarification=clarification, created_at=turn.created_at,
                            steps=[] if revoked else turn.planner_trace.get("steps", []),
                            answer=answer, answer_error=error,
                            run_ids=run_ids, assistant_message=None if revoked else turn.assistant_message)


def _run_result(run, scope):
    if run.scope_digest != scope[1]:
        raise ResourceNotFoundError("查询范围已变更，无法查看原结果")
    if run.result is None:
        if run.domain == "scholarship" and run.applied_query.get("source") != "applications":
            return query_notice("unsupported_domain").model_copy(update={
                "query_run_id": run.id, "conversation_id": run.conversation_id, "turn_id": run.turn_id,
            })
        raise ResourceNotFoundError("此历史查询未保存原结果，请重新提问")
    try:
        result = ResultEnvelope.model_validate(run.result)
    except ValidationError:
        raise ResourceNotFoundError("此历史查询结果无法读取，请重新提问") from None
    if (result.status != "ok" or result.query_run_id != run.id or result.turn_id != run.turn_id
            or result.conversation_id != run.conversation_id or result.summary.data_as_of != run.data_as_of):
        raise ResourceNotFoundError("历史查询结果与原回执不一致")
    return result


_TOOL_RETRIES_EXHAUSTED = "查询参数纠错次数已用完"
_SAFE_VALIDATION_REASONS = {
    "Unarchived records require submitted_latest",
    "time_range.field='archived_at' requires basis='current_effective_archives'",
    "operation='portrait' requires a student_id, student_name, or student_number filter",
    "operation='portrait' does not support group_by",
    "group_by must not contain duplicates",
    "include must not contain duplicates",
}


def _tool_validation_message(argument, error, body):
    messages = []
    for issue in error.errors(include_input=False, include_url=False)[:4]:
        kind = issue["type"]
        location = issue["loc"]
        context = issue.get("ctx", {})
        if kind == "extra_forbidden":
            location, message = location[:-1], "请移除未定义的字段"
            if not location:
                schema = next(tool["inputSchema"] for tool in TOOLS if tool["name"] == argument)
                known = sorted(schema["properties"].keys() & body.keys())
                if known:
                    message += "。请用原工具重试，按原值仅传这几个字段：" + "、".join(known)
                    message += "。不要换用其他工具或改动已识别字段的含义。"
        elif kind == "union_tag_invalid" and argument == MCP_QUERY_TOOL and context["tag"] == "year":
            message = "自然年请用 spec.time_range 的 from 和 to，学生入学年级请用 field=grade。"
        elif kind == "union_tag_invalid":
            message = f"请选择合法类型 {context['expected_tags']}"
        elif kind == "literal_error":
            message = f"请使用合法值 {context['expected']}"
        elif kind == "value_error":
            reason = str(context["error"])
            message = reason if reason in _SAFE_VALIDATION_REASONS else "请检查字段和筛选条件是否兼容"
        else:
            message = "请检查字段是否齐全且类型正确"
        path = ".".join((argument, *(str(part) for part in location)))
        messages.append(f"{path}：{message}")
    return "；".join(dict.fromkeys(messages))


def _parse_tool_query(name, body):
    try:
        params, spec = parse_tool(name, body)
    except ValidationError as error:
        raise RetryableToolInputError(_tool_validation_message(name, error, body)) from None
    except ValueError:
        raise RetryableToolInputError("请检查查询参数和筛选条件。") from None
    explicit_id = next((item.value for item in spec.filters if item.field == "student_id"
                        and item.operator == "eq" and item.value != SELECTED_STUDENT), None)
    return params, spec, explicit_id


class TeacherQueryEngine:
    def __init__(self, session_factory, planner=None, *, grants: TurnGrantStore | None = None, session_root=None):
        self.session_root = session_root
        self.sessions = session_factory
        self.active_turns = ActiveTurns(session_factory)
        self.planner = planner if planner is not None else build_planner()
        self.grants = grants if grants is not None else InMemoryTurnGrantStore()

    def _write_once(self, actor, record, write, replay):
        try:
            with self.sessions.begin() as session:
                previous = _receipt(session, record)
                user = _user(session, actor)
                if previous:
                    return replay(session, user, previous.response)
                receipt = Idempotency(**record, response={})
                session.add(receipt)
                session.flush()
                result, receipt.response = write(session, user)
                return result
        except IntegrityError:
            with self.sessions() as session:
                previous = _receipt(session, record)
                if previous:
                    return replay(session, _user(session, actor), previous.response)
            raise

    def create_conversation(self, actor, *, domain="paper", title=None, idempotency_key):
        record = _request_record(actor, "teacher_agent.create", idempotency_key, {"domain": domain, "title": title})

        def write(session, user):
            from ..harness.sessions import create_session

            conversation = create_session(session, user, domain=domain, title=title)
            return _summary(conversation), {"conversation_id": conversation.id}

        def replay(session, user, receipt):
            return _summary(owned_record(session, user, QueryConversation, receipt["conversation_id"]))

        return self._write_once(actor, record, write, replay)

    def list_conversations(self, actor, *, limit=50, offset=0, status="active"):
        from ..harness.sessions import list_sessions

        with self.sessions() as session:
            rows = list_sessions(session, _user(session, actor), status=status, limit=limit, offset=offset)
            return [_summary(row) for row in rows]

    def update_conversation(self, actor, conversation_id, change):
        from ..harness.sessions import update_session

        with self.sessions.begin() as session:
            return _summary(update_session(session, _user(session, actor), conversation_id, change))

    def _native_answer(self, turn, user, conversation_id, scope, results):
        marker = turn.planner_trace.get("native")
        if not self.session_root or not marker or turn.answer_error:
            return turn
        native = read_turn(self.session_root, user.role, user.id, conversation_id, scope[1], marker)
        if native:
            question, text = native
            if question:
                turn = replace(turn, user_message=question)
            try:
                answer = parse_answer(text, results)
            except ValueError:
                return turn
            prompt = turn.clarification_message
            if answer.kind != "answer":
                prompt = next(b.text for b in answer.blocks if b.type == "Text")
            return replace(turn, answer=answer.model_dump(mode="json"), clarification_message=prompt)
        return turn

    def get_conversation(self, actor, conversation_id):
        with self.sessions() as session:
            user = _user(session, actor)
            conversation = owned_record(session, user, QueryConversation, conversation_id)
            scope = query_scope(session, user)
            rows = [StoredTurn.load(raw) for raw in conversation.turns_json]
            runs_by_id = self._conversation_runs(session, conversation)
            turns, latest, results = [], None, []
            earlier_results = {}
            for index, turn in enumerate(rows):
                try:
                    turn, runs = self._turn_with_runs(turn, runs_by_id)
                    if any(item.scope_digest != scope[1] for item in runs):
                        raise ResourceNotFoundError("查询范围已变更，无法查看原结果")
                    specs = [_stored_view(item.applied_query, scope, item.scope_digest) for item in runs]
                    spec = specs[-1] if specs else None
                    saved = None
                    if turn.planner_trace.get("native") and all(item.result is not None for item in runs):
                        saved = [_run_result(item, scope) for item in runs]
                        turn = self._native_answer(turn, user, conversation_id, scope, saved)
                    notice = _stored_notice(session, turn, scope)
                    clarification = notice.clarification if notice else None
                    if index == len(rows) - 1:
                        if any(item.result is None for item in runs):
                            turns.append(_timeline(replace(turn, run_ids=[], answer=None,
                                                           answer_error="此历史查询未保存原结果，请重新提问")))
                            continue
                        results = saved if saved is not None else [_run_result(item, scope) for item in runs]
                        latest = results[-1] if results else notice.model_copy(
                            update={"conversation_id": conversation.id, "turn_id": turn.id},
                        )
                    elif saved and turn.answer:
                        earlier_results[turn.id] = saved
                    turns.append(_timeline(turn, spec, clarification=clarification,
                                           results=results if index == len(rows) - 1 else saved))
                except ResourceNotFoundError:
                    turns.append(_timeline(turn, revoked=True))
            try:
                active = _stored_view(conversation.active_query_spec, scope, conversation.scope_digest_snapshot)
            except ResourceNotFoundError:
                active = None
            return ConversationDetail(conversation=_summary(conversation), active_query=active, turns=turns,
                                      earlier_results=earlier_results, latest_result=latest, latest_results=results)

    def execute_spec(self, actor, spec, *, parent_run_id=None):
        with self.sessions.begin() as session:
            user = _user(session, actor)
            scope = query_scope(session, user)
            spec = resolve_subjects(spec, roster(session, scope[0]))
            return record_run(session, user, spec, scope, parent_run_id=parent_run_id)

    def replay_run(self, actor, run_id):
        with self.sessions() as session:
            user = _user(session, actor)
            run = owned_record(session, user, QueryRun, run_id)
            return _run_result(run, query_scope(session, user))

    @staticmethod
    def _conversation_runs(session, conversation, ids=None):
        query = select(QueryRun).where(
            QueryRun.conversation_id == conversation.id, QueryRun.teacher_id == conversation.teacher_id,
        )
        if ids is not None:
            query = query.where(QueryRun.id.in_(ids))
        return {run.id: run for run in session.scalars(query)}

    @staticmethod
    def _turn_with_runs(turn, runs_by_id):
        runs = [runs_by_id.get(ident) for ident in turn.run_ids]
        if any(run is None or run.turn_id != turn.id for run in runs):
            raise ResourceNotFoundError("记录不存在或无权访问")
        if turn.status == "unsupported_domain" and runs and turn.input_mode == "structured_spec":
            return replace(turn, run_ids=[]), []
        return turn, runs

    def _replay_turn(self, session, user, conversation_id, receipt):
        # A concurrent request can commit its turn and receipt after this session
        # first loaded the conversation. Read the turn list after seeing the receipt.
        conversation = session.scalar(select(QueryConversation).where(
            QueryConversation.id == conversation_id, QueryConversation.teacher_id == user.id,
        ).execution_options(populate_existing=True))
        if conversation is None:
            raise ResourceNotFoundError("记录不存在或无权访问")
        raw = next((item for item in conversation.turns_json if item["id"] == receipt["turn_id"]), None)
        if raw is None:
            raise ResourceNotFoundError("记录不存在或无权访问")
        turn = StoredTurn.load(raw)
        turn, runs = TeacherQueryEngine._turn_with_runs(
            turn, TeacherQueryEngine._conversation_runs(session, conversation, turn.run_ids),
        )
        scope = query_scope(session, user)
        results = [_run_result(item, scope) for item in runs]
        turn = self._native_answer(turn, user, conversation_id, scope, results)
        notice = _stored_notice(session, turn, scope)
        result = results[-1] if results else notice.model_copy(update={"conversation_id": conversation.id, "turn_id": turn.id})
        timeline = _timeline(turn, result.applied_query, results=results,
                             clarification=notice.clarification if notice else result.clarification)
        return TurnResponse(conversation_id=conversation.id, conversation_lock_version=conversation.lock_version,
                            turn=timeline, result=result, results=results)

    @staticmethod
    def _append_turn(session, conversation, version, scope, turn, *, active_query=None):
        values = dict(lock_version=version + 1, turn_count=turn.turn_index, updated_at=turn.created_at,
                      turns_json=[*conversation.turns_json, {key: value for key, value in asdict(turn).items()
                                                            if key not in ("assistant_message", "clarification_message",
                                                                           "candidate_tokens", "selection_query", "answer",
                                                                           "answer_error")
                                                            or value is not None}])
        if active_query is not None:
            values.update(active_query_spec=active_query, active_domain=active_query["domain"], scope_digest_snapshot=scope[1],
                          scope_size_snapshot=len(scope[0]))
        changed = session.execute(update(QueryConversation).where(
            QueryConversation.id == conversation.id, QueryConversation.teacher_id == conversation.teacher_id,
            QueryConversation.status == "active", QueryConversation.lock_version == version,
        ).values(**values))
        if changed.rowcount != 1:
            raise ConcurrencyConflictError("对话已变化，请刷新后重试")
        session.add(Audit(actor_id=conversation.teacher_id, action="teacher_agent.turn", object_id=turn.id))

    def _history(self, session, conversation, scope, user):
        turns = [StoredTurn.load(raw) for raw in conversation.turns_json[-2:]]
        runs = self._conversation_runs(session, conversation, [key for turn in turns for key in turn.run_ids])
        history = []
        for turn in turns:
            try:
                _, owned = self._turn_with_runs(turn, runs)
                queries = []
                for run in owned:
                    spec = _stored_view(run.applied_query, scope, run.scope_digest)
                    view = planner_view(spec).model_dump(mode="json", by_alias=True, exclude_defaults=True)
                    view["domain"] = spec.domain
                    view["operation"] = spec.operation
                    queries.append(view)
            except ResourceNotFoundError:
                continue
            if (any(run.scope_digest != scope[1] for run in owned)
                    or turn.planner_trace.get("scope") != scope[1]):
                continue
            item = {"turn": turn.turn_index, "status": turn.status,
                    "question": turn.user_message[:500], "queries": queries}
            if (turn.planner_trace.get("native") or {}).get("revision"):
                restored = self._native_answer(turn, user, conversation.id, scope, [_run_result(run, scope) for run in owned])
                if restored.answer:
                    item["answer"] = restored.answer
            history.append(item)
        return tuple(history)

    def submit_turn(self, actor, conversation_id, request, *, idempotency_key):
        record = _request_record(actor, f"teacher_agent.turn/{conversation_id}", idempotency_key,
                                 request.model_dump(mode="json", by_alias=True))
        entry = request.input
        parent_run_id = entry.parent_run_id if entry.mode == "drilldown_patch" else None
        if entry.mode == "natural_language":
            parent_run_id = entry.context_run_id
        with self.sessions() as session:
            user = _user(session, actor)
            conversation = owned_record(session, user, QueryConversation, conversation_id)
            receipt = _receipt(session, record)
            if receipt:
                return self._replay_turn(session, user, conversation_id, receipt.response)
            version = conversation.lock_version
            if conversation.status != "active" or request.expected_lock_version not in (None, version):
                raise ConcurrencyConflictError("对话已变化，请刷新后重试")
            scope = query_scope(session, user)
            try:
                if parent_run_id:
                    parent = owned_record(session, user, QueryRun, parent_run_id)
                    if parent.conversation_id != conversation_id:
                        raise ResourceNotFoundError("该查询不属于当前对话")
                    previous = _stored_view(parent.applied_query, scope, parent.scope_digest)
                else:
                    previous = _stored_view(conversation.active_query_spec, scope, conversation.scope_digest_snapshot)
            except ResourceNotFoundError:
                previous = None
                if parent_run_id or entry.mode == "drilldown_patch":
                    raise
            if entry.mode == "natural_language":
                prior = next((row["planner_trace"].get("native") for row in reversed(conversation.turns_json)
                              if row["input_mode"] == "natural_language"), None)
                native = NativeSession(self.session_root, user.role, user.id, conversation_id, scope[1], prior) if self.session_root else None
                history = self._history(session, conversation, scope, user)
                preferences = load_preferences(session, user.id)
        if entry.mode == "natural_language":
            key = actor.user_id, conversation_id, idempotency_key
            request = PlanRequest(entry.message, planner_view(previous), datetime.now(ZoneInfo("Asia/Shanghai")).date(),
                                  budget=TurnBudget.from_env(), history=history, preferences=preferences, session=native)
            with self.active_turns.register(key, scope[1], entry.message, self.planner.mode):
                return self._agent_turn(actor, conversation_id, record, version, scope[1], previous, request)

        def write(session, user):
            conversation = owned_record(session, user, QueryConversation, conversation_id)
            if conversation.status != "active" or conversation.lock_version != version:
                raise ConcurrencyConflictError("对话已变化，请刷新后重试")
            current_scope = query_scope(session, user)
            current = previous
            if parent_run_id:
                parent = owned_record(session, user, QueryRun, parent_run_id)
                current = _stored_view(parent.applied_query, current_scope, parent.scope_digest)
            elif current and current_scope[1] != scope[1]:
                current = _stored_view(current.model_dump(mode="json", by_alias=True), current_scope, scope[1])
            if entry.mode == "structured_spec":
                spec, label = entry.spec, "结构化查询"
            else:
                if current is None:
                    raise TeacherAgentError("请先选择要筛选的查询结果")
                try:
                    spec = apply_patch(current, entry.patch)
                except (ValidationError, ValueError) as error:
                    raise TeacherAgentError("筛选条件与当前查询不兼容") from error
                label = "筛选查询"
            spec = resolve_subjects(spec, roster(session, current_scope[0]))
            turn_id = uid()
            result = record_run(session, user, spec, current_scope, conversation_id=conversation.id,
                                turn_id=turn_id, parent_run_id=parent_run_id)
            if result.clarification and result.clarification.student_candidates and spec:
                prompt = result.clarification.model_copy(update={"selection_query": with_subject(spec, [SELECTED_STUDENT])})
                result = result.model_copy(update={"clarification": prompt})
            run_ids = [result.query_run_id] if result.query_run_id else []
            resolved = spec if run_ids else None
            raw = resolved.model_dump(mode="json", by_alias=True) if resolved else None
            turn = StoredTurn(turn_id, conversation.turn_count + 1, entry.mode, label, raw, {"mode": "direct", "scope": current_scope[1]},
                              "succeeded" if result.status == "ok" else result.status, run_ids, now())
            if result.clarification and result.clarification.student_candidates:
                turn = replace(turn, candidate_tokens=[turn.candidate_token(c.student_id)
                                                       for c in result.clarification.student_candidates],
                               selection_query=result.clarification.selection_query.model_dump(mode="json", by_alias=True))
            self._append_turn(session, conversation, version, current_scope, turn,
                              active_query=raw)
            timeline = _timeline(turn, resolved, clarification=result.clarification)
            response = TurnResponse(conversation_id=conversation.id, conversation_lock_version=version + 1,
                                    turn=timeline, result=result, results=[result] if run_ids else [])
            return response, {"turn_id": turn.id}

        return self._write_once(actor, record, write,
                                lambda session, user, receipt: self._replay_turn(session, user, conversation_id, receipt))

    @contextmanager
    def _grant(self, actor, conversation_id, version, digest, selected, budget):
        token = "turn_" + secrets.token_urlsafe(32)
        key = hashlib.sha256(token.encode()).hexdigest()

        def issue_token():
            with self.sessions() as session:
                self._active_scope(session, actor.user_id, conversation_id, version, digest, actor.role)
            self.grants.issue(key, ActiveTurnGrant(
                actor.user_id, conversation_id, uid(), version, digest, selected, budget, role=actor.role,
            ))
            with self.sessions() as session:
                self._active_scope(session, actor.user_id, conversation_id, version, digest, actor.role)
            return token

        try:
            yield issue_token, key
        finally:
            self.grants.revoke(key)

    @staticmethod
    def _active_scope(session, teacher_id, conversation_id, version, digest, role):
        user = session.get(User, teacher_id)
        if ActorContext.from_user(user).role != role:
            raise ForbiddenRoleError("当前身份已变化，请重新提问")
        conversation = owned_record(session, user, QueryConversation, conversation_id)
        scope = query_scope(session, user)
        if scope[1] != digest or conversation.lock_version != version or conversation.status != "active":
            raise ConcurrencyConflictError("查询期间对话或指导范围已变化，请重新提问")
        return user, conversation, scope

    def _grant_scope(self, session, grant):
        return self._active_scope(session, grant.teacher_id, grant.conversation_id, grant.version, grant.scope_digest, grant.role)

    def query_for_agent(self, token: str, raw: dict[str, object], call_id: str | None, name: str):
        key = hashlib.sha256(token.encode()).hexdigest()
        with self.grants.claim(key) as grant, self.sessions() as session:
            user, _, scope = self._grant_scope(session, grant)
            if grant.tool_failures > grant.budget.max_tool_retries:
                raise PlannerInvalidOutputError(_TOOL_RETRIES_EXHAUSTED)
            if not call_id or call_id in grant.call_ids:
                raise PlannerInvalidOutputError("查询调用标识缺失或重复")
            if grant.query_count >= grant.budget.max_queries:
                raise ResourceNotFoundError("本轮查询次数已用完")
            grant.call_ids = [*grant.call_ids, call_id]
            try:
                params, spec, explicit_id = _parse_tool_query(name, raw)
                return self._preview_agent_query(session, user, scope, grant, params, spec, explicit_id)
            except RetryableToolInputError as error:
                grant.tool_failures += 1
                failure = error
                if grant.tool_failures > grant.budget.max_tool_retries:
                    failure = PlannerInvalidOutputError(_TOOL_RETRIES_EXHAUSTED)
        raise failure

    @staticmethod
    def _preview_agent_query(session, user, scope, grant, params, spec, explicit_id):
        selected = grant.selected
        if SELECTED_STUDENT in student_ids(spec) and not selected:
            raise RetryableToolInputError("student_id 中的 selected-student 必须对应已指定的学生。")
        resolved = resolve_agent_spec(spec, selected, roster(session, scope[0]))
        subjects = student_ids(resolved)
        pending = grant.clarification_subjects
        if pending is None and len(subjects) > 1 and any(
            item.field in ("student_name", "student_number") for item in spec.filters
        ):
            pending = grant.clarification_subjects = subjects
        if pending is not None and (explicit_id not in pending or subjects != [explicit_id]):
            if grant.selection_query is None:
                grant.selection_query = with_subject(spec, [SELECTED_STUDENT])
            clarification = student_clarification(session, pending)
            return {"clarification": clarification.model_dump(mode="json")}
        run_id = uid()
        result = materialize(session, user, resolved, run_id=run_id, data_as_of=now())
        if result.clarification:
            grant.clarification_subjects = [candidate.student_id for candidate in result.clarification.student_candidates]
            grant.selection_query = with_subject(spec, [SELECTED_STUDENT])
            return {"clarification": result.clarification.model_dump(mode="json")}
        view = turn_tool_view(result, params)
        receipt = {**view, "run": f"r{grant.query_count + 1}", "bindings": binding_options(result)}
        grant.calls.append({"result": result, "receipt": receipt})
        return receipt

    def _agent_turn(self, actor, conversation_id, record, version, digest, previous, request):
        budget = request.budget
        control = current_turn.get()
        for attempt in range(budget.max_turn_retries + 1):
            request = replace(request, user_message=control.start())
            try:
                with request.session or nullcontext():
                    return self._agent_turn_attempt(actor, conversation_id, record, version, digest,
                                                    student_ids(previous), request, attempt)
            except (PlannerUnavailableError, PlannerInvalidOutputError, SQLAlchemyError) as error:
                with self.sessions() as session:
                    receipt = _receipt(session, record)
                    if receipt:
                        return self._replay_turn(session, _user(session, actor), conversation_id, receipt.response)
                    if isinstance(error, SQLAlchemyError):
                        raise
                    self._active_scope(session, actor.user_id, conversation_id, version, digest, actor.role)
                if attempt == budget.max_turn_retries:
                    raise
                if isinstance(error, PlannerInvalidOutputError) and not isinstance(error, RetryablePlannerOutputError):
                    raise
                feedback = str(error) if isinstance(error, RetryablePlannerOutputError) else None
                request = replace(request, retry_query=True, feedback=feedback)

    def _agent_turn_attempt(self, actor, conversation_id, record, version, digest, selected, request, attempt):
        with self._grant(actor, conversation_id, version, digest, selected, request.budget) as (issue_token, key):
            observed = None

            def verify_receipts(receipts):
                nonlocal observed
                observed = receipts

            def resolve_results(receipts):
                with self.grants.claim(key) as active:
                    calls = active.calls[:len(receipts)]
                    if receipts != [call["receipt"] for call in calls]:
                        raise PlannerInvalidOutputError("查询回执内容与授权结果不一致")
                    return [call["result"] for call in calls]

            control = current_turn.get()
            control.resolve_results = resolve_results
            try:
                text = self.planner.analyze(replace(request, verify_receipts=verify_receipts), issue_token)
                control.settled()
                marker = request.session.capture(text, control.question) if request.session else None
                request = replace(request, user_message=control.question)
            except TimeoutError:
                raise PlannerUnavailableError("规划服务超时", retry_after_seconds=1) from None

            revision = None

            def finish(session, user):
                nonlocal revision
                user, conversation, scope = self._grant_scope(session, grant)
                if grant.tool_failures > grant.budget.max_tool_retries:
                    raise PlannerInvalidOutputError(_TOOL_RETRIES_EXHAUSTED)
                if observed is not None and observed != [call["receipt"] for call in grant.calls]:
                    raise PlannerInvalidOutputError("查询回执内容与授权结果不一致")
                results = [save_result(session, user, scope, call["result"], conversation_id=conversation_id,
                                       turn_id=grant.turn_id) for call in grant.calls]
                raw = results[-1].applied_query.model_dump(mode="json", by_alias=True) if results else None
                answer, error = None, None
                try:
                    answer = parse_answer(text, results)
                except ValueError as exc:
                    if results and revision is None and request.budget.max_turn_retries > 0:
                        revision = [
                            {"run": f"r{index}", "domain": result.applied_query.domain,
                             "query": applied_query_view(result.applied_query),
                             "pagination": result.pagination.model_dump() if result.pagination else None,
                             "item_count": len(result.items),
                             "metrics": {m.key: m.value for m in result.summary.metrics if m.group_key is None},
                             "breakdown": [row.model_dump(include={"group_key", "record_count", "student_count"})
                                           for row in result.summary.breakdown[:20]],
                             **binding_options(result)}
                            for index, result in enumerate(results, 1)
                        ]
                        raise RetryablePlannerOutputError(str(exc)) from exc
                    if not results and attempt < request.budget.max_turn_retries:
                        raise RetryablePlannerOutputError(
                            f"{exc} 本轮没有成功查询，无可用 run。需要数据请先调用工具。"
                            '无数据也须遵守协议，例如 {"kind":"clarification","blocks":[{"type":"Text","text":"说明"}]}。'
                            '按实际意图选择 kind。'
                        ) from exc
                    if not results and not grant.clarification_subjects:
                        raise PlannerInvalidOutputError("助手未能生成有效回答，请重试。") from exc
                    if results:
                        error = ("回答引用与查询结果不符，请查看下方原始结果。" if isinstance(exc, AnswerBindingError)
                                 else "查询已完成。回答格式有误，以下是原始结果。")
                clarification = None
                status = "succeeded" if results else "chat_reply"
                if grant.clarification_subjects:
                    clarification = student_clarification(session, grant.clarification_subjects)
                    clarification = clarification.model_copy(update={"selection_query": grant.selection_query})
                    status = "clarification_needed"
                elif answer and answer.kind != "answer":
                    status = "clarification_needed" if answer.kind == "clarification" else "unsupported_domain"
                    clarification = ClarificationPrompt(message=next(b.text for b in answer.blocks if b.type == "Text"))
                safe_question, _ = prepare_question(request.user_message, roster(session, scope[0]))
                if marker and any(student_id in request.user_message for student_id in scope[0]):
                    marker.pop("user_message", None)
                if marker and error:
                    marker["invalid"] = True
                if marker and revision and answer:
                    request.session.save_revision(text)
                finished = control.journal.append(session, "finished")
                steps = snapshot(finished)["steps"]
                turn = StoredTurn(
                    grant.turn_id, conversation.turn_count + 1, "natural_language",
                    safe_question or "教师查询", raw,
                    {"mode": self.planner.mode, "query_count": grant.query_count, "scope": scope[1],
                     **({"steps": steps} if steps else {}),
                     **({"native": marker} if marker else {})},
                    status, [item.query_run_id for item in results], now(),
                    answer=history_answer(answer) if answer else None, answer_error=error,
                )
                if clarification and clarification.student_candidates:
                    tokens = [turn.candidate_token(c.student_id) for c in clarification.student_candidates]
                    selection = grant.selection_query.model_dump(mode="json", by_alias=True) if grant.selection_query else None
                    turn = replace(turn, candidate_tokens=tokens, selection_query=selection)
                self._append_turn(session, conversation, version, scope, turn,
                                  active_query=raw if status == "succeeded" else None)
                if marker:
                    request.session.publish()
                final = (results[-1] if results else ResultEnvelope(
                    status=status, clarification=clarification, conversation_id=conversation_id, turn_id=turn.id,
                ))
                timeline = _timeline(turn, final.applied_query, clarification=clarification).model_copy(
                    update={"answer": answer, "answer_error": error})
                return TurnResponse(conversation_id=conversation_id, conversation_lock_version=version + 1,
                                    turn=timeline, result=final, results=results), {"turn_id": turn.id}

            def commit():
                with control.committing():
                    return self._write_once(actor, record, finish,
                                            lambda session, user, receipt: self._replay_turn(
                                                session, user, conversation_id, receipt,
                                            ))

            with self.grants.finalize(key) as grant:
                try:
                    return commit()
                except RetryablePlannerOutputError as error:
                    if not revision:
                        raise
                    with self.sessions() as session:
                        self._grant_scope(session, grant)
                    try:
                        control.revising()
                        text = self.planner.revise(request.user_message, text, str(error), revision)
                    except (TimeoutError, PlannerUnavailableError, PlannerInvalidOutputError):
                        text = ""
                    return commit()

    def archive_conversation(self, actor, conversation_id):
        from ..harness.sessions import archive_session

        with self.sessions.begin() as session:
            archive_session(session, _user(session, actor), conversation_id)
