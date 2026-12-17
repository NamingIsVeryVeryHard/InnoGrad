"""Plan teacher queries or analyze scoped results using the dedicated Pi deployment."""

import asyncio
import json
import os
import re
import stat
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore
from typing import Literal, Protocol
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
from .contract import (
    MCP_QUERY_TOOL, MCP_SERVER, SUBJECT_FIELDS, UNSUPPORTED_DOMAIN_MESSAGE,
    ACHIEVEMENT_FIELDS, ChatReplyAction, ClarifyAction, DomainName, PaperQuerySpec, PatchSpecAction,
    PlannerConfigError, PlannerInvalidOutputError, PlannerOutput, PlannerOutputAdapter, PlannerUnavailableError,
    QuerySpec,
    ReplaceSpecAction, TurnBudget, UnsupportedAction, apply_patch,
)
from .mcp_tools import TOOLS, TOOL_NAMES, PaperInput
from .privacy import SELECTED_STUDENT, planner_view, with_subject


PlannerMode = Literal["innoagent", "chat"]
TOOL_NAME = "mcp"
MCP_INVALID_ARGS = "TEACHER_QUERY_ARGS_INVALID: args 必须是 JSON 对象或其 JSON 字符串。"
SKILL_NAME = "teacher-query-planner"
CLARIFY = "请明确查询范围、筛选条件或学生。"
INVALID = "规划服务未返回有效的查询计划"
UNAVAILABLE = "规划服务暂时不可用"
INSTRUCTIONS = (
    "2026年是自然年，用time_range，不能用年级过滤。只有2026级、2026年级才用year。两者可同时出现。"
    "软著用software_copyright、registration_date、registration_status（已登记registered）。"
    "科研项目用research_project、completion_date、student_role。竞赛获奖用competition、award_date、award_level。"
    "学术交流用exchange、activity_date、participation_mode。按各自日期筛选，无时间条件则省略time_range。"
    "以上四类成果仅用domain、operation、basis、time_range、filters、page、page_size。切换类别用replace。"
    "今年论文发表情况是全年 status_date、按 publication_status 分组、无发表状态筛选。"
    "明确要求已发表、已录用或已投稿时才筛选。统计用 aggregate，名单用 list。"
    "追问用 patch 保留原条件；待审和待补正用 submitted_latest。"
    "博士、硕士用 degree 筛选，值保留中文。并列提出的各项筛选都要保留。"
    "指定学生仅用 student_id eq selected-student；画像用 portrait 并清空 group_by。"
    "域未启用用 unsupported，查询意图不明确用 clarify。禁止猜测姓名、学号或其他筛选值。"
)
DIALOGUE_INSTRUCTIONS = (
    "你是教师工作台助手，理解自然语言，可以回答问候、一般问题和使用咨询。"
    "用户要查看系统内论文、软著、项目、竞赛或学术交流数据时，生成查询 action 并遵循上述筛选规则；博士生、硕士生分别对应博士、硕士。"
    "普通对话用 reply，直接用用户的语言回答。缺少必要的查询条件时用 clarify，具体指出缺少什么。"
    "reply 不得声称已查询、引用未取得的系统数据或生成名单。"
    "要求查询某人但没有指定学生标记时，请用 clarify 提示从名单选择学生。"
)
REPAIR = "上一轮缺少唯一有效的结构化计划。请依据原问题和契约重新提交一次。replace 只传 action 和 spec，patch 只传 action 和 patch。"


@dataclass(frozen=True, slots=True)
class PlanRequest:
    user_message: str
    previous_spec: QuerySpec | None
    today: date
    enabled_domains: tuple[DomainName, ...] = ("paper", *ACHIEVEMENT_FIELDS)
    budget: TurnBudget = TurnBudget()
    dialogue_history: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class PlannerTrace:
    mode: PlannerMode
    action: Literal["replace", "patch", "clarify", "unsupported", "direct", "reply"]
    latency_ms: int
    skill: str | None = None
    skill_hash: str | None = None
    repair_attempts: int = 0
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class PlanResult:
    output: PlannerOutput
    trace: PlannerTrace


class QueryPlanner(Protocol):
    mode: PlannerMode

    def plan(self, request: PlanRequest) -> PlanResult: ...


def _result(mode, start, output, repairs=0):
    return PlanResult(output, PlannerTrace(
        mode, output.action, round((time.monotonic() - start) * 1000),
        skill=SKILL_NAME if mode == "innoagent" else None, repair_attempts=repairs,
    ))


def _unsupported(domain):
    return UnsupportedAction(requested_domain=domain, message=UNSUPPORTED_DOMAIN_MESSAGE)


def _previous_view(spec):
    if spec and any(item.field in SUBJECT_FIELDS for item in spec.filters):
        spec = with_subject(spec, [SELECTED_STUDENT])
    return planner_view(spec)


@dataclass(frozen=True, slots=True)
class TeacherAgentConfig:
    mode: PlannerMode
    base_url: str = ""
    model: str = ""
    skill: str = SKILL_NAME
    expected_skill_hash: str | None = None
    timeout_seconds: int | None = None
    queue_timeout_seconds: int = 5
    max_attempts: int = 1
    max_concurrency: int = 4
    shares_review_endpoint: bool = False
    allow_internal_http: bool = False
    grant_dir: str = ""
    freeform_chat: bool = False

    def __post_init__(self):
        if self.timeout_seconds is None:
            object.__setattr__(self, "timeout_seconds", 120 if self.mode == "innoagent" else 25)


def validate_endpoint_url(base_url: str, *, allow_internal_http: bool = False) -> str:
    url = base_url.strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        if (parsed.scheme not in ("https", "http") or not parsed.hostname or port == 0
                or parsed.username is not None or parsed.password is not None
                or any(char in url for char in "?#\\") or any(char.isspace() for char in url)):
            raise ValueError
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "::1", "127.0.0.1") and not allow_internal_http:
            raise ValueError
    except ValueError:
        raise PlannerConfigError("规划服务地址无效或未启用安全传输") from None
    return url


def teacher_agent_config() -> tuple[TeacherAgentConfig, str]:
    mode = os.getenv("TEACHER_AGENT_MODE", "innoagent").strip().lower()
    if mode not in ("innoagent", "chat"):
        raise PlannerConfigError("未知的教师规划模式")
    review_url = os.getenv("AI_BASE_URL", "").strip().rstrip("/")
    allow_http = os.getenv("TEACHER_AGENT_ALLOW_INTERNAL_HTTP", os.getenv("AI_ALLOW_INTERNAL_HTTP", "")
                           if mode == "chat" else "") == "1"
    url = validate_endpoint_url(os.getenv("TEACHER_AGENT_BASE_URL", review_url if mode == "chat" else ""),
                                allow_internal_http=allow_http)
    shared = url == review_url
    grant_dir = os.getenv("TEACHER_AGENT_GRANT_DIR", "") if mode == "innoagent" else ""
    if mode == "innoagent" and (shared or not Path(grant_dir).is_absolute()):
        raise PlannerConfigError("请配置教师专用服务地址和授权目录")
    model = os.getenv("TEACHER_AGENT_MODEL", os.getenv("AI_MODEL", "") if shared and mode == "chat" else "")
    if mode == "chat" and not model.strip():
        raise PlannerConfigError("聊天规划模式需要指定模型")
    try:
        timeout_value = os.getenv("TEACHER_AGENT_TIMEOUT_SECONDS")
        timeout = int(timeout_value) if timeout_value is not None else None
        queue = int(os.getenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "5"))
        concurrency = int(os.getenv("TEACHER_AGENT_MAX_CONCURRENCY", "4"))
        if (timeout is not None and timeout < 1) or concurrency < 1 or queue < 0:
            raise ValueError
    except ValueError:
        raise PlannerConfigError("规划服务超时或并发配置无效") from None
    key = os.getenv("TEACHER_AGENT_API_KEY", os.getenv("AI_API_KEY", "") if shared and mode == "chat" else "")
    return TeacherAgentConfig(
        mode=mode,
        base_url=url,
        model=model.strip(),
        timeout_seconds=timeout,
        queue_timeout_seconds=queue,
        max_concurrency=concurrency,
        shares_review_endpoint=shared,
        allow_internal_http=allow_http,
        grant_dir=grant_dir,
        freeform_chat=mode == "chat" and os.getenv("TEACHER_AGENT_FREEFORM_CHAT") == "1",
    ), key


@lru_cache
def _service_slots(base_url, capacity):
    return BoundedSemaphore(capacity)


def _http_status(response):
    if response.status_code in (409, 429, 503):
        raise PlannerUnavailableError("规划服务繁忙", retry_after_seconds=1)
    if response.status_code in (401, 403, 404) or response.is_redirect:
        raise PlannerConfigError("请检查规划服务地址、权限和协议")
    if not response.is_success:
        raise PlannerUnavailableError(UNAVAILABLE)


def _validate(raw, request, *, freeform=False):
    output = PlannerOutputAdapter.validate_python(raw)
    if isinstance(output, ChatReplyAction):
        if not freeform:
            raise ValueError("chat replies disabled")
        return output
    if isinstance(output, ClarifyAction):
        return output if freeform else ClarifyAction(message=CLARIFY)
    if isinstance(output, UnsupportedAction):
        return _unsupported("scholarship") if output.requested_domain == "scholarship" else ClarifyAction(message=CLARIFY)
    if isinstance(output, PatchSpecAction):
        if request.previous_spec is None:
            raise ValueError("missing previous spec")
        spec = apply_patch(request.previous_spec, output.patch)
    else:
        spec = output.spec
    if spec.domain not in request.enabled_domains:
        return _unsupported(spec.domain)
    # A calendar year must not silently become an admission cohort.
    message = "".join(request.user_message.split())
    calendar_years = set(re.findall(r"((?:19|20)\d{2})年(?!级)", message))
    cohorts = set(re.findall(r"((?:19|20)\d{2})年?级", message))
    new_filters = output.patch.set_filters if isinstance(output, PatchSpecAction) else spec.filters
    for item in new_filters:
        if item.field == "year":
            years = item.value if isinstance(item.value, list) else [item.value]
            if any(year[:4] in calendar_years - cohorts for year in years):
                raise ValueError("Calendar year used as cohort")
    if (len(calendar_years) == 1 and spec.time_range and
            not re.search(r"月|日|季度|半年|至今|截至|学年|以前|以后|之前|之后|以来|上旬|下旬|年初|年底|年末|至|到", message)):
        year = next(iter(calendar_years))
        period = spec.time_range
        if period.date_from == f"{year}-01-01" and period.date_to == request.today.isoformat():
            full = period.model_copy(update={"date_to": f"{year}-12-31"})
            if isinstance(output, ReplaceSpecAction):
                output = ReplaceSpecAction(spec=spec.model_copy(update={"time_range": full}))
            elif output.patch.time_range:
                output = PatchSpecAction(patch=output.patch.model_copy(update={"time_range": full}))
    selectors = [item for item in spec.filters if item.field in SUBJECT_FIELDS]
    needs_subject = "指定学生" in request.user_message
    previous_subject = request.previous_spec and any(item.field in SUBJECT_FIELDS for item in request.previous_spec.filters)
    if selectors or needs_subject:
        if (not (needs_subject or previous_subject) or len(selectors) != 1 or selectors[0].field != "student_id"
                or selectors[0].value != SELECTED_STUDENT or selectors[0].operator != "eq"):
            raise ValueError("invalid local selector")
    return output


def _payload(request):
    return json.dumps({
        "user_message": request.user_message, "today": request.today.isoformat(),
        "previous_spec": request.previous_spec.model_dump(mode="json", by_alias=True) if request.previous_spec else None,
        "enabled_domains": request.enabled_domains,
        "dialogue_history": request.dialogue_history,
    }, ensure_ascii=False, separators=(",", ":"))


class _ExternalTransport:
    mode: PlannerMode

    def __init__(self, config: TeacherAgentConfig, *, api_key="", transport=None):
        self.config = config
        self._url = validate_endpoint_url(config.base_url, allow_internal_http=config.allow_internal_http)
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._transport = transport
        self._slots = _service_slots(self._url, 1 if self.mode == "innoagent" else config.max_concurrency)

    def _call(self, operation, *args):
        if not self._slots.acquire(timeout=self.config.queue_timeout_seconds):
            raise PlannerUnavailableError("规划服务繁忙", retry_after_seconds=1)
        try:
            return asyncio.run(self._run(operation, args))
        except (TimeoutError, httpx.TimeoutException):
            raise PlannerUnavailableError("规划服务超时", retry_after_seconds=1) from None
        except httpx.HTTPError:
            raise PlannerUnavailableError(UNAVAILABLE) from None
        finally:
            self._slots.release()

    async def _run(self, operation, args):
        async with httpx.AsyncClient(base_url=self._url, headers=self._headers, timeout=self.config.timeout_seconds,
                                     transport=self._transport, trust_env=False, follow_redirects=False) as client:
            return await operation(client, *args)


class ChatCompletionQueryPlanner(_ExternalTransport):
    mode = "chat"

    @property
    def freeform_chat(self):
        return self.config.freeform_chat

    def plan(self, request: PlanRequest) -> PlanResult:
        start = time.monotonic()
        request = replace(request, previous_spec=_previous_view(request.previous_spec))
        output, repairs = self._call(self._plan, request)
        return _result(self.mode, start, output, repairs)

    async def _plan(self, client, request):
        async with asyncio.timeout(self.config.timeout_seconds), self._conversation(client, request) as submit:
            for repair in range(2):
                try:
                    return _validate(await submit(repair), request, freeform=self.freeform_chat), repair
                except (KeyError, IndexError, TypeError, ValueError):
                    if repair:
                        raise PlannerInvalidOutputError(INVALID) from None

    @asynccontextmanager
    async def _conversation(self, client, request):
        schema = json.dumps(PlannerOutputAdapter.json_schema(by_alias=True), ensure_ascii=False, separators=(",", ":"))
        instructions = (DIALOGUE_INSTRUCTIONS if self.freeform_chat else "你是教师成果查询规划器。只生成结构化查询计划。") + INSTRUCTIONS
        messages = [{"role": "system", "content": f"{instructions} 只返回符合以下 JSON Schema 的 JSON 对象：{schema}"},
                    {"role": "user", "content": _payload(request)}]

        async def submit(repair):
            if repair:
                messages.append({"role": "user", "content": REPAIR})
            response = await client.post("chat/completions", json={
                "model": self.config.model, "messages": messages, "temperature": 0,
                "response_format": {"type": "json_object"},
            })
            _http_status(response)
            choice = response.json()["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError("incomplete")
            text = choice["message"]["content"]
            if not isinstance(text, str) or len(text) > 64_000:
                raise ValueError("invalid content")
            messages.append({"role": "assistant", "content": text})
            return json.loads(text)

        yield submit


async def _object(client, method, path, **kwargs):
    response = await client.request(method, path, **kwargs)
    _http_status(response)
    try:
        value = response.json()
        if not isinstance(value, dict):
            raise ValueError
        return value
    except ValueError:
        raise PlannerConfigError("规划服务返回了不兼容的协议") from None


def _resource_id(value):
    return isinstance(value, str) and re.fullmatch(r"[\w.-]{1,255}", value) and value not in (".", "..", "tmp")


async def _delete_session(client, session_id):
    path = f"api/sessions/{quote(session_id, safe='')}"
    response = await client.delete(path)
    if response.status_code == 409:
        status = await _object(client, "GET", f"api/chat/status/{session_id}")
        turn = (status.get("stream") or {}).get("turnId")
        if _resource_id(turn):
            await _object(client, "POST", f"api/chat/{session_id}/{turn}/abort")
        response = await client.delete(path)
        while response.status_code == 409:
            await asyncio.sleep(0.1)
            response = await client.delete(path)
    if response.status_code != 404:
        _http_status(response)


@contextmanager
def _session_grant(directory, session_id, issue_token: Callable[[], str]):
    root = Path(directory)
    if not root.is_absolute():
        raise PlannerConfigError("请配置教师查询授权专用绝对目录")
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise PlannerConfigError("教师查询授权目录必须为服务账户私有")
        target = root / session_id
        with NamedTemporaryFile(dir=root) as staging:
            staging.write(issue_token().encode("ascii"))
            staging.flush()
            os.link(staging.name, target)
    except (OSError, UnicodeError):
        raise PlannerConfigError("无法创建本次教师查询授权") from None
    try:
        yield
    finally:
        target.unlink(missing_ok=True)


def _reject_json_constant(_value):
    raise ValueError("Nonfinite JSON constant")


@lru_cache(maxsize=1)
def _compact_domain_schema() -> str:
    schema = PaperInput.model_json_schema()
    definitions = schema["$defs"]
    spec = definitions[schema["properties"]["spec"]["$ref"].rsplit("/", 1)[1]]["properties"]
    time_range = definitions["PaperTimeRange"]
    filters = {}
    for field, ref in spec["filters"]["items"]["discriminator"]["mapping"].items():
        properties = definitions[ref.rsplit("/", 1)[1]]["properties"]
        value = properties["value"]
        scalar = next(choice for choice in value.get("anyOf", [value]) if choice["type"] != "array")
        operator = properties["operator"]
        filters[field] = {
            "operator": operator["enum"] if "enum" in operator else [operator["const"]],
            "value": scalar.get("enum", scalar["type"]),
        }
    return json.dumps({
        "spec_fields": list(spec),
        "operation": spec["operation"]["enum"],
        "basis": spec["basis"]["enum"],
        "time_range": {
            **dict.fromkeys(time_range["required"], "YYYY-MM-DD"),
            "field": time_range["properties"]["field"]["enum"],
        },
        "group_by": spec["group_by"]["items"]["enum"],
        "distinct_subject": spec["distinct_subject"]["enum"],
        "include": spec["include"]["items"]["enum"],
        "filter_fields": filters,
    }, ensure_ascii=False, separators=(",", ":"))


def _validate_tool_target(arguments) -> bool:
    if (not isinstance(arguments, dict) or arguments.keys() != {"server", "tool", "args"}
            or arguments["server"] != MCP_SERVER or not isinstance(arguments["tool"], str)
            or arguments["tool"] not in TOOL_NAMES):
        raise PlannerInvalidOutputError("查询工具参数无效")
    inner = arguments["args"]
    if isinstance(inner, str):
        try:
            inner = json.loads(inner, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError):
            return False
    if arguments["tool"] == MCP_QUERY_TOOL:
        return isinstance(inner, dict) and inner.keys() == {"spec"} and isinstance(inner["spec"], dict)
    return isinstance(inner, dict)


_MCP_SCHEMA_ERROR = re.compile(
    r"data(?: must NOT have (?:(?:more|fewer) than [0-9]+ |additional )properties|"
    r"(?:/[A-Za-z0-9_~-]+)* (?:"
    r"must be (?:object|array|string|integer|number|boolean|null|equal to (?:constant|one of the allowed values))|"
    r"must match (?:a schema in (?:anyOf|oneOf)|exactly one schema in oneOf|pattern \"[^\n\"]+\")|"
    r"must have required property '[A-Za-z0-9_]+'|must NOT have additional properties|"
    r"must NOT have (?:more|fewer) than [0-9]+ (?:items|characters)|must [<>]=? -?[0-9]+))"
)


def _local_validation_error(event, invalid_args: bool, tool: str):
    result = event.get("result")
    if not isinstance(result, dict):
        return False
    details = result.get("details")
    content = result.get("content")
    if not isinstance(content, list) or len(content) != 1:
        return False
    part = content[0]
    if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str):
        return False
    text = part["text"]
    if details == {}:
        if invalid_args and text == MCP_INVALID_ARGS:
            return True
        return text.startswith(f'Validation failed for tool "{TOOL_NAME}":\n') and "\n\nReceived arguments:\n" in text
    if (not isinstance(details, dict) or details.get("mode") != "call"
            or details.get("server") != MCP_SERVER or details.get("tool") != tool
            or details.get("error") != "call_failed" or "mcpResult" in details
            or not isinstance(message := details.get("message"), str)):
        return False
    return (text.startswith(f"Failed to call tool: {message}\n\nExpected parameters:\n")
            and all(_MCP_SCHEMA_ERROR.fullmatch(error) for error in message.split(", ")))


def _tool_outcome(event, invalid_args: bool, tool: str) -> Literal["query", "clarification", "retry"]:
    is_error = event.get("isError")
    if is_error is True and _local_validation_error(event, invalid_args, tool):
        return "retry"

    result = event.get("result")
    details = result.get("details") if isinstance(result, dict) else None
    if (not isinstance(details, dict) or details.get("mode") != "call"
            or details.get("server") != MCP_SERVER or details.get("tool") != tool):
        raise PlannerInvalidOutputError("查询工具未成功执行")
    receipt = details.get("mcpResult")
    if not isinstance(receipt, dict) or not isinstance(is_error, bool) or receipt.get("isError") is not is_error:
        raise PlannerInvalidOutputError("查询工具未成功执行")
    structured = receipt.get("structuredContent")
    if not isinstance(structured, dict):
        raise PlannerInvalidOutputError("查询工具缺少有效结果")
    code = structured.get("code")
    if is_error:
        if details.get("error") == "tool_error" and code == "RETRYABLE_TOOL_INPUT":
            return "retry"
    elif "error" not in details:
        if code == "CLARIFICATION_NEEDED" and "query_run_id" not in structured:
            return "clarification"
        run_id = structured.get("query_run_id")
        if code is None and isinstance(run_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", run_id):
            return "query"
    raise PlannerInvalidOutputError("查询工具未成功执行")


class InnoAgentQueryPlanner(_ExternalTransport):
    mode = "innoagent"

    def analyze(self, request: PlanRequest, issue_token: Callable[[], str]) -> str:
        return self._call(self._analyze, request, issue_token)

    async def _analyze(self, client, request, issue_token):
        defaults = PaperQuerySpec().model_dump_json(by_alias=True, exclude_none=True)
        budget = request.budget
        proxy_query = json.dumps(
            {"server": MCP_SERVER, "tool": MCP_QUERY_TOOL, "args": {"spec": {}}}, separators=(",", ":"),
        )
        flat_tools = [tool for tool in TOOLS if tool["name"] != MCP_QUERY_TOOL]
        prompt = (
            f"/skill:{SKILL_NAME} 根据问题自主选择 MCP 工具。每次独立传完整条件，论文示例 mcp({proxy_query})。"
            "需要跨领域比较时分别查询，按 student_id 关联并检查分页。奖学金申请不等于获奖。"
            f"\n其他工具及参数：{json.dumps(flat_tools, ensure_ascii=False, separators=(',', ':'))}\n"
            f"最多 {budget.max_queries} 次成功查询，"
            f"同一轮最多纠错 {budget.max_tool_retries} 次。用中文直接给出结论，每句都带对应查询的引用。"
            "计数只用工具返回的 metric_refs 完整值，系统会填入数值。省略开场、过程和额外总结。"
            "正文使用带引用的纯文本。成功查询有数据时，主动按技能为当轮问题设计一个响应式、可交互的 visual-html，"
            "从 window.__INNOGRAD_DATA__.runs 读取实际数据。短标题最多突出一个关键数字。"
            "首屏先放回答问题的主视图和主要操作，避免重复指标卡，标签清楚，图表关闭入场动画。"
            "正文、标题和界面使用教师日常用语。写「查看已发表论文」，不要写「下钻」或「可下钻」。"
            "年度发表概览和博士生追问直接遍历 run.breakdown，逐行渲染原生按钮，直接用已中文化的 row.label"
            "（如「已发表」）作为可见文字和可访问名称，点击时原样传入 row.drilldownPatch。"
            "不要按推测的英文状态键预筛选或重建分组。"
            "论文列表中用「材料详情」按钮打开对应材料。问题不明确时直接询问。"
            f"\n{MCP_SERVER}/{MCP_QUERY_TOOL} 的参数字段和可选值：\n{_compact_domain_schema()}"
            f"\n默认查询：{defaults}\n{_payload(request)}"
        )
        async with AsyncExitStack() as cleanup, asyncio.timeout(self.config.timeout_seconds):
            session_id = await cleanup.enter_async_context(self._session(client))
            with _session_grant(self.config.grant_dir, session_id, issue_token):
                return await self._analysis_stream(client, session_id, prompt, budget)

    @asynccontextmanager
    async def _session(self, client):
        settings = await _object(client, "GET", "api/settings")
        memory = settings.get("memory")
        if not isinstance(memory, dict) or not all(memory.get(f"l{level}Enabled") is False for level in (1, 2, 3)):
            raise PlannerConfigError("教师规划实例需要关闭跨会话记忆")
        name = f"teacher-query-{uuid4().hex}"
        workspace = await _object(client, "POST", "api/workspaces", json={"name": name, "isTemp": False})
        workspace_id = workspace.get("id")
        if not _resource_id(workspace_id) or workspace.get("name") != name or workspace.get("isTemp") is not False:
            raise PlannerConfigError("规划服务未创建独立工作区")
        session_id = None
        terminal_error = False
        try:
            session = await _object(client, "POST", "api/sessions", json={"workspaceId": workspace_id})
            if not _resource_id(session.get("id")):
                raise PlannerConfigError("规划会话标识无效")
            session_id = session["id"]
            if session.get("workspaceId") != workspace_id:
                raise PlannerConfigError("规划会话未绑定到独立工作区")
            yield session_id
        except (PlannerConfigError, PlannerInvalidOutputError):
            terminal_error = True
            raise
        finally:
            try:
                async with asyncio.timeout(self.config.timeout_seconds):
                    try:
                        if session_id:
                            await _delete_session(client, session_id)
                    finally:
                        response = await client.delete(f"api/workspaces/{workspace_id}", params={"removeFiles": 1})
                        if response.status_code != 404:
                            _http_status(response)
            except PlannerUnavailableError:
                if not terminal_error:
                    raise
            except (TimeoutError, httpx.HTTPError):
                if not terminal_error:
                    raise PlannerUnavailableError("规划工作区清理未完成") from None

    async def _analysis_stream(self, client, session_id, prompt, budget: TurnBudget):
        request_id = str(uuid4())
        body = {"prompt": prompt, "sessionId": session_id, "clientRequestId": request_id}
        async with client.stream("POST", "api/chat/stream", json=body) as response:
            _http_status(response)
            started = set()
            finished = set()
            proposed = set()
            invalid_args = set()
            targets = {}
            successful_queries = 0
            tool_retries = 0
            text = []
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    raise PlannerInvalidOutputError("规划流缺少回合结束事件")
                try:
                    envelope = json.loads(data)
                except ValueError:
                    raise PlannerInvalidOutputError("规划事件格式无效") from None
                if (not isinstance(envelope, dict) or envelope.get("sessionId") != session_id
                        or envelope.get("clientRequestId") != request_id or not isinstance(envelope.get("event"), dict)):
                    raise PlannerInvalidOutputError("规划事件与请求不匹配")
                event = envelope["event"]
                kind = event.get("type")
                if not isinstance(kind, str):
                    raise PlannerInvalidOutputError("规划事件类型无效")
                if kind == "error":
                    raise PlannerUnavailableError(UNAVAILABLE)
                if kind in ("aborted", "question", "permission_request"):
                    raise PlannerInvalidOutputError("规划回合中止或需要额外授权")
                if kind in ("tool_call_start", "tool_call_delta"):
                    name = event.get("toolName")
                    if name is not None and (not isinstance(name, str) or not TOOL_NAME.startswith(name)):
                        raise PlannerConfigError("规划实例启用了额外工具")
                elif kind in ("tool_call_end", "tool_start", "tool_update", "tool_end"):
                    if event.get("toolName") != TOOL_NAME:
                        raise PlannerConfigError("规划实例启用了额外工具")
                    call_id = event.get("toolCallId")
                    if not isinstance(call_id, str) or not call_id:
                        raise PlannerInvalidOutputError("查询调用缺少标识")
                    if kind in ("tool_call_end", "tool_start"):
                        args = event.get("args")
                        if not _validate_tool_target(args):
                            invalid_args.add(call_id)
                        if targets.setdefault(call_id, args["tool"]) != args["tool"]:
                            raise PlannerInvalidOutputError("调用的工具名称发生变化")
                    if kind == "tool_call_end":
                        if call_id in proposed or call_id in started:
                            raise PlannerInvalidOutputError("重复的查询调用")
                        proposed.add(call_id)
                    elif kind == "tool_start":
                        if call_id in started:
                            raise PlannerInvalidOutputError("重复的查询调用")
                        if successful_queries + len(started) - len(finished) >= budget.max_queries:
                            raise PlannerInvalidOutputError("本次查询次数超限")
                        started.add(call_id)
                        text.clear()
                    elif kind in ("tool_update", "tool_end"):
                        if call_id not in started or call_id in finished:
                            raise PlannerInvalidOutputError("查询调用未正确配对")
                        if kind == "tool_end":
                            outcome = _tool_outcome(event, call_id in invalid_args, targets[call_id])
                            if call_id in invalid_args and outcome != "retry":
                                raise PlannerInvalidOutputError("查询工具参数无效")
                            if outcome == "query":
                                successful_queries += 1
                            elif outcome == "retry":
                                tool_retries += 1
                                if tool_retries > budget.max_tool_retries:
                                    raise PlannerInvalidOutputError("本次查询纠错次数超限")
                            finished.add(call_id)
                            text.clear()
                elif kind == "system_event" and event.get("eventType") in ("message_start", "auto_retry_start"):
                    text.clear()
                elif kind == "text_delta":
                    delta = event.get("delta")
                    if not isinstance(delta, str) or started != finished:
                        raise PlannerInvalidOutputError("无效的分析文本")
                    text.append(delta)
                elif kind == "done":
                    analysis = "".join(text).strip()
                    if started != finished or not proposed <= finished or not analysis:
                        raise PlannerInvalidOutputError("查询分析未完成")
                    return analysis
            raise PlannerUnavailableError("规划服务连接提前结束")


def build_planner() -> QueryPlanner | InnoAgentQueryPlanner:
    config, api_key = teacher_agent_config()
    planner = InnoAgentQueryPlanner if config.mode == "innoagent" else ChatCompletionQueryPlanner
    return planner(config, api_key=api_key)
