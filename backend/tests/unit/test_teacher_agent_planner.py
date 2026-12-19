import json
import os
from collections.abc import Callable
from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest

from test_pi_submission import END, assistant, install_pi_rpc

from app.teacher_agent.contract import (
    PaperQuerySpec,
    PaperTimeRange,
    PlannerConfigError,
    PlannerInvalidOutputError,
    PlannerUnavailableError,
    StudentIdFilter,
    TurnBudget,
)
from app.teacher_agent.mcp_tools import TOOL_NAMES, TOOLS, PaperInput
from app.teacher_agent.planner import (
    ProviderQueryPlanner,
    PlanRequest,
    QueryPlanner,
    build_planner,
    teacher_agent_config,
)


TODAY = date(2026, 11, 19)


def request(message, previous_spec=None):
    return PlanRequest(message, previous_spec, TODAY, verify_receipts=Mock())


@pytest.mark.parametrize("mode", ["rules", "chat", "agent", "other", ""])
def test_rejects_unsupported_runtime(monkeypatch, mode):
    monkeypatch.setenv("AI_MODE", mode)
    monkeypatch.setenv("AI_BASE_URL", "https://teacher.example")
    monkeypatch.setenv("AI_MODEL", "gateway")
    monkeypatch.setenv("AI_API_KEY", "unused")
    with pytest.raises(PlannerConfigError):
        teacher_agent_config()


@pytest.mark.parametrize("name", ["BASE_URL", "MODEL", "API_KEY"])
def test_retired_teacher_overrides_cannot_replace_missing_shared_settings(pi_runtime, monkeypatch, name):
    create, _, _, _ = pi_runtime
    monkeypatch.setenv("TEACHER_AGENT_" + name, "https://unused.invalid")
    monkeypatch.delenv("AI_" + name)
    with pytest.raises(PlannerConfigError):
        create([])


TOKEN = "test-only-private-capability"


def tool_start(call_id="first", *, name="query_papers", **fields):
    return {
        "type": "tool_execution_start", "toolCallId": call_id, "toolName": name,
        "args": {"spec": {}}, **fields,
    }


def tool_update(call_id="first", **fields):
    return {**tool_start(call_id, **fields), "type": "tool_execution_update",
            "partialResult": {"content": []}}


def tool_end(call_id="first", *, name="query_papers", is_error=False, **fields):
    return {
        "type": "tool_execution_end", "toolCallId": call_id, "toolName": name,
        "isError": is_error, **fields,
    }


def result_details(**details):
    return {"details": details}


@pytest.fixture
def issue_token():
    return Mock(return_value=TOKEN)


@pytest.fixture
def pi_runtime(tmp_path, monkeypatch):
    grants = tmp_path / "grants"
    prompt = tmp_path / "prompt"
    work = tmp_path / "work"
    monkeypatch.setenv("TEACHER_AGENT_API_KEY", "unrelated")
    monkeypatch.setenv("NODE_OPTIONS", "unrelated")
    monkeypatch.setenv("MCP_DIRECT_TOOLS", "all")
    monkeypatch.setenv("TEACHER_AGENT_MCP_ADAPTER", "unused")
    for key, value in {
        "AI_MODE": "pi", "AI_BASE_URL": "https://teacher.example", "AI_MODEL": "model/name", "AI_API_KEY": "fixture-key",
        "TEACHER_AGENT_MCP_URL": "http://127.0.0.1/mcp", "TEACHER_AGENT_GRANT_DIR": grants,
    }.items():
        monkeypatch.setenv(key, str(value))

    def create(events, *, delay=0, status=0, revision=False):
        install_pi_rpc(
            tmp_path, monkeypatch, events, token=None if revision else TOKEN,
            delay=delay, status=status, review_skill=False,
        )
        return build_planner()

    return create, grants, work, prompt


def parameter_attempt(call_id, *, local=False, args=None):
    if args is None:
        args = {"spec": {"time_range": {"field": "invalid"}}}
    result = {
        "content": [{"type": "text", "text": (
            'Validation failed for tool "query_papers":\n'
            f'  - /spec: Expected valid input\n\nReceived arguments:\n{json.dumps(args)}'
        )}],
        "details": {},
    } if local else result_details(code="RETRYABLE_TOOL_INPUT")
    return [
        tool_start(call_id, args=args),
        tool_end(call_id, is_error=True, result=result),
    ]


def successful_attempt(call_id, run="r1"):
    return [
        tool_start(call_id),
        tool_end(call_id, result=result_details(query_run_id=f"run-{call_id}", run=run)),
    ]


def test_pi_receives_complete_business_tool_schemas(pi_runtime, issue_token):
    create, _, _, prompt = pi_runtime
    events = [*successful_attempt("query"), assistant("结果。"), END]
    assert create(events).analyze(request("论文"), issue_token) == "结果。"

    tools = json.loads(prompt.with_name("tools.json").read_text())
    assert tools == TOOLS
    provider = json.loads(prompt.with_name("provider").read_text())
    assert provider["baseUrl"] == "https://teacher.example"
    assert provider["models"][0]["id"] == "model/name"
    assert "InnoGrad" in prompt.with_name("system").read_text()
    schemas = {tool["name"]: tool["inputSchema"] for tool in tools}
    assert set(schemas) == TOOL_NAMES
    assert schemas["query_papers"] == PaperInput.model_json_schema()


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("timed", [False, True])
def test_parameter_error_can_be_corrected_in_same_stream(pi_runtime, issue_token, local, timed):
    create, grant, _, prompts = pi_runtime
    answer = '{"blocks":[{"type":"Fact","run":"r1","metric":"paper_record_count"}]}'
    events = [
        *parameter_attempt("wrong", local=local),
        assistant("intermediate"),
        *successful_attempt("corrected"),
        assistant(answer),
        END,
    ]
    if timed:
        events[1]["durationMs"] = 1
    assert create(events).analyze(request("论文"), issue_token) == answer
    assert prompts.is_file()
    issue_token.assert_called_once_with()
    assert not list(grant.iterdir())


@pytest.mark.parametrize("errors", [2, 3])
def test_local_and_callback_errors_share_retry_budget(pi_runtime, issue_token, errors):
    create, _, _, _ = pi_runtime
    events = [
        event
        for index in range(errors)
        for event in parameter_attempt(str(index), local=index % 2 == 1)
    ]
    for index in range(5):
        events.extend(successful_attempt(f"success-{index}", f"r{index + 1}"))
    events.extend([assistant("结果。"), END])
    planner = create(events)
    if errors == 2:
        assert planner.analyze(request("论文"), issue_token) == "结果。"
    else:
        with pytest.raises(PlannerInvalidOutputError, match="纠错次数"):
            planner.analyze(request("论文"), issue_token)


@pytest.mark.parametrize("case", ["corrected", "forged-success", "unmatched", "over-budget"])
def test_pi_native_unknown_tool_rejection(
    pi_runtime: tuple[
        Callable[[list[dict[str, object]]], QueryPlanner], Path, Path, Path
    ],
    issue_token: Callable[[], str],
    case: str,
) -> None:
    create, _, _, _ = pi_runtime
    name = "query_paper"
    events: list[dict[str, object]] = [{**tool_start("wrong", name=name)}]
    if case == "forged-success":
        result: dict[str, object] = {"details": {"query_run_id": "run-wrong", "run": "r1"}}
    else:
        result = {
            "content": [{"type": "text", "text": f"Tool {name} not found"}],
            "details": {},
        }
    events.append(
        {
            **tool_end(
                "unmatched" if case == "unmatched" else "wrong",
                name=name,
                is_error=case != "forged-success",
                result=result,
            )
        }
    )
    if case == "over-budget":
        events.extend(
            [
                {**tool_start("bad-input")},
                {**tool_end("bad-input", is_error=True, result=result_details(code="RETRYABLE_TOOL_INPUT"))},
            ]
        )
    if case != "forged-success":
        events.extend(
            [
                {**tool_start("corrected")},
                {**tool_end("corrected", result=result_details(query_run_id="run-corrected", run="r1"))},
            ]
        )

    answer = "结果。"
    events.extend([{**assistant(answer)}, {**END}])
    verify_receipts = Mock()
    turn = PlanRequest(
        "论文", None, TODAY, budget=TurnBudget(max_tool_retries=1), verify_receipts=verify_receipts
    )
    planner = create(events)
    if case == "corrected":
        assert planner.analyze(turn, issue_token) == answer
        verify_receipts.assert_called_once_with([{"query_run_id": "run-corrected", "run": "r1"}])
    else:
        with pytest.raises(PlannerInvalidOutputError, match="纠错次数" if case == "over-budget" else None):
            planner.analyze(turn, issue_token)


def test_configured_query_budget_applies_to_prompt_and_stream(pi_runtime, issue_token, monkeypatch):
    create, _, _, prompts = pi_runtime
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUERIES", "1")
    events = [
        *successful_attempt("first"),
        *successful_attempt("second"),
        assistant("结果。"),
        END,
    ]
    turn = PlanRequest("论文", None, TODAY, budget=TurnBudget.from_env(), verify_receipts=Mock())
    with pytest.raises(PlannerInvalidOutputError, match="查询次数"):
        create(events).analyze(turn, issue_token)
    assert "最多 1 次成功查询" in prompts.read_text()


def test_clarification_uses_neither_a_card_nor_a_tool_retry(pi_runtime, issue_token):
    create, _, _, _ = pi_runtime
    clarification = tool_end("ask", result=result_details(
        code="CLARIFICATION_NEEDED", clarification={"question": "请指定时间。"},
    ))
    events = [tool_start("ask"), clarification]
    events.extend(parameter_attempt("wrong"))
    events.extend(parameter_attempt("local", local=True))
    for index in range(5):
        events.extend(successful_attempt(f"success-{index}", f"r{index + 1}"))
    events.extend([assistant("结果。"), END])
    assert create(events).analyze(request("论文"), issue_token) == "结果。"


@pytest.mark.parametrize("duration", [{}, {"durationMs": 12}])
@pytest.mark.parametrize("result", [
    result_details(code="NOT_FOUND"),
    result_details(code="CONVERSATION_CHANGED"),
    result_details(code="INVALID_PLANNER_OUTPUT"),
    result_details(code="UNAUTHORIZED"),
    result_details(),
    {"details": {}, "content": [{"type": "text", "text": 'Validation failed for tool "query_papers":\n'}]},
    {"details": {}, "content": [
        {"type": "text", "text": 'Validation failed for tool "list_papers":\n  - invalid\n\nReceived arguments:\n{}'},
    ]},
    {"details": {"code": "DENIED"}, "content": [
        {"type": "text", "text": 'Validation failed for tool "query_papers":\n  - invalid\n\nReceived arguments:\n{}'},
    ]},
])
def test_unknown_error_is_fatal_even_if_corrected_later(pi_runtime, issue_token, result, duration):
    create, _, _, _ = pi_runtime
    events = [
        tool_start("denied"),
        tool_end("denied", is_error=True, result=result, **duration),
        *successful_attempt("corrected"), assistant("结果。"), END,
    ]
    with pytest.raises(PlannerInvalidOutputError) as caught:
        create(events).analyze(request("论文"), issue_token)
    assert caught.value.status_code == 502


@pytest.mark.parametrize("args", [
    None, [], True, 1, '{"spec":{}}', '{"spec":',
    {}, {"patch": {}}, {"spec": None}, {"spec": {}, "patch": {}}, {"spec": {}, "extra": {}},
])
def test_malformed_arguments_cannot_produce_a_successful_result(pi_runtime, issue_token, args):
    create, _, _, _ = pi_runtime
    events = [*successful_attempt("first"), assistant("结果。"), END]
    events[0]["args"] = args
    with pytest.raises(PlannerInvalidOutputError, match="工具参数" if isinstance(args, dict) else "无效的执行事件"):
        create(events).analyze(request("论文"), issue_token)


@pytest.mark.parametrize("args", [{}, {"spec": None}, {"spec": {}, "patch": {}}])
def test_local_schema_error_can_be_repaired_after_success(pi_runtime, issue_token, args):
    create, _, _, _ = pi_runtime
    answer = '{"blocks":[{"type":"Fact","run":"r1","compare_run":"r2","operation":"difference"}]}'
    events = [
        *successful_attempt("first"),
        *parameter_attempt("wrong", local=True, args=args),
        *successful_attempt("corrected", "r2"),
        assistant(answer), END,
    ]
    assert create(events).analyze(request("论文"), issue_token) == answer


@pytest.mark.parametrize("receipt_tool", ["list_competitions", "query_papers"])
def test_competition_stream_requires_receipt_for_the_called_tool(pi_runtime, issue_token, receipt_tool):
    create, _, _, _ = pi_runtime
    answer = '{"surfaces":[{"component":"Evidence","run":"r1"}]}'
    events = [
        tool_start(name="list_competitions", args={"year": 2026}),
        tool_update(name="list_competitions", args={"year": 2026}),
        tool_end(name=receipt_tool, result=result_details(query_run_id="competition-run", run="r1")),
        assistant(answer), END,
    ]
    planner = create(events)
    turn = request("列出2026年竞赛获奖情况")
    if receipt_tool == "list_competitions":
        assert planner.analyze(turn, issue_token) == answer
    else:
        with pytest.raises(PlannerInvalidOutputError):
            planner.analyze(turn, issue_token)


@pytest.mark.parametrize(("is_error", "result"), [
    (False, {"details": []}),
    (False, result_details()),
    (False, result_details(query_run_id="run-first")),
    (False, result_details(query_run_id="run-first", run="r0")),
    (False, result_details(query_run_id="run-first", run="r2")),
    (False, result_details(query_run_id="../invalid", run="r1")),
    (False, result_details(code="CLARIFICATION_NEEDED")),
    (True, result_details(code="RETRYABLE_TOOL_INPUT", run="r1")),
    (True, result_details(code="RETRYABLE_TOOL_INPUT", query_run_id="run-first")),
    (False, result_details(code="RETRYABLE_TOOL_INPUT")),
    (True, result_details(code="CLARIFICATION_NEEDED")),
    (True, result_details(code="UNRECOGNIZED")),
    (0, result_details(query_run_id="run-first", run="r1")),
    (False, {"isError": 0, **result_details(query_run_id="run-first", run="r1")}),
    (False, {"isError": True, **result_details(query_run_id="run-first", run="r1")}),
])
def test_tool_end_requires_matching_receipt_and_status(pi_runtime, issue_token, is_error, result):
    create, _, _, _ = pi_runtime
    events = [
        tool_start(),
        tool_end(is_error=is_error, result=result),
        assistant("结果。"),
        END,
    ]
    with pytest.raises(PlannerInvalidOutputError):
        create(events).analyze(request("论文"), issue_token)


@pytest.mark.parametrize(("run_id", "run"), [("run-first", "r2"), ("run-other", "r1"), ("run-other", "r3")])
def test_inconsistent_receipts_are_fatal_even_if_followed_by_a_valid_call(pi_runtime, issue_token, run_id, run):
    create, _, _, _ = pi_runtime
    events = [
        *successful_attempt("first"),
        tool_start("second"),
        tool_end("second", result=result_details(query_run_id=run_id, run=run)),
        *successful_attempt("corrected", "r2"),
        assistant("结果。"), END,
    ]
    with pytest.raises(PlannerInvalidOutputError, match="回执"):
        create(events).analyze(request("论文"), issue_token)


def test_revise_gets_only_supplied_context_without_tools_or_grant(pi_runtime):
    create, grants, work, prompt = pi_runtime
    context = {
        "question": "论文总数？",
        "rejected": '{"blocks":[{"type":"Fact","run":"r2"}]}',
        "error": "r2 未返回该指标",
        "available": [{"run": "r1", "metrics": {"paper_record_count": 2}}],
    }
    answer = '{"blocks":[{"type":"Fact","run":"r1","metric":"paper_record_count"}]}'
    planner = create([assistant(answer[:12], answer[12:]), END], revision=True)
    assert planner.revise(**context) == answer
    assert json.loads(prompt.read_text().splitlines()[-1]) == context
    assert not grants.exists()
    assert not os.path.exists(work.read_text())


def test_revise_rejects_even_a_valid_business_tool_call(pi_runtime):
    create, grants, work, _ = pi_runtime
    planner = create([*successful_attempt("query"), assistant("结果。"), END], revision=True)
    with pytest.raises(PlannerInvalidOutputError):
        planner.revise("论文", "{}", "缺少指标", [])
    assert not grants.exists()
    assert not os.path.exists(work.read_text())


def test_turn_budget_reads_defaults_and_overrides(monkeypatch):
    for name in ("MAX_QUERIES", "MAX_TOOL_RETRIES", "MAX_TURN_RETRIES"):
        monkeypatch.delenv(f"TEACHER_AGENT_{name}", raising=False)
    assert TurnBudget.from_env() == TurnBudget(8, 2, 1)
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUERIES", "8")
    monkeypatch.setenv("TEACHER_AGENT_MAX_TOOL_RETRIES", "0")
    monkeypatch.setenv("TEACHER_AGENT_MAX_TURN_RETRIES", "3")
    assert TurnBudget.from_env() == TurnBudget(8, 0, 3)
    monkeypatch.setenv("TEACHER_AGENT_MAX_QUERIES", "0")
    with pytest.raises(PlannerConfigError):
        TurnBudget.from_env()


def test_pi_isolated_turn_returns_only_final_answer(pi_runtime, issue_token, caplog):
    create, grants, work, prompt = pi_runtime
    answer = '{"blocks":[{"type":"Fact","run":"r1","metric":"paper_record_count"}],"surfaces":[]}'
    events = [assistant("intermediate"), *successful_attempt("a"), *successful_attempt("b", "r2"),
              assistant(answer), END]
    previous = PaperQuerySpec(
        filters=[StudentIdFilter(value="selected-student")],
        time_range=PaperTimeRange.model_validate({"from": "2025-01-01", "to": "2025-12-31", "field": "status_date"}),
    )
    history = ({"turn": 1, "question": "论文", "status": "ok", "queries": [{"domain": "paper"}]},)
    turn = PlanRequest("对比这位学生的投稿和发表情况", previous, TODAY, history=history,
                       retry_query=True, feedback="r2 未返回该指标", verify_receipts=Mock())
    planner = create(events)
    assert isinstance(planner, ProviderQueryPlanner)
    assert planner.analyze(turn, issue_token) == answer
    issue_token.assert_called_once_with()
    turn.verify_receipts.assert_called_once_with([
        {"query_run_id": "run-a", "run": "r1"}, {"query_run_id": "run-b", "run": "r2"},
    ])
    text = prompt.read_text()
    assert "/skill:" not in text and "SKILL.md" not in text
    system = prompt.with_name("system").read_text()
    assert "SKILL.md" not in system and turn.user_message not in system
    assert all(view in system for view in ("Metric", "BarChart", "LineChart", "DonutChart", "DataTable", "RecordSearch",
                                        "Heading", "Tabs", "Section", "Evidence", "Portrait"))
    assert "Followup" not in system
    payload = json.loads(text.splitlines()[-1])
    assert payload["today"] == TODAY.isoformat()
    assert payload["user_message"] == turn.user_message
    assert payload["previous_spec"] == previous.model_dump(mode="json", by_alias=True)
    assert payload["history"] == list(history)
    assert payload["feedback"] == turn.feedback
    assert payload["retry_query"] is True
    assert not os.path.exists(work.read_text())
    assert not list(grants.iterdir())
    assert TOKEN not in caplog.text + text


def test_no_query_can_return_clarification_with_private_default_grants(pi_runtime, issue_token, monkeypatch):
    create, _, work, _ = pi_runtime
    monkeypatch.delenv("TEACHER_AGENT_GRANT_DIR")
    answer = '{"kind":"clarification","blocks":[{"type":"Text","text":"请指定查询时间。"}]}'
    planner = create([assistant(answer), END])
    assert planner.analyze(request("看看"), issue_token) == answer
    first = work.read_text()
    assert not os.path.exists(first)
    assert planner.analyze(request("再看看"), issue_token) == answer
    assert work.read_text() != first
    assert not os.path.exists(work.read_text())


def test_busy_planner_rejects_another_turn_before_issuing_its_grant(pi_runtime, issue_token, monkeypatch):
    create, _, _, _ = pi_runtime
    monkeypatch.setenv("TEACHER_AGENT_MAX_CONCURRENCY", "1")
    monkeypatch.setenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "0")
    planner = create([assistant("结果。"), END])

    def issue_first():
        with pytest.raises(PlannerUnavailableError, match="繁忙") as error:
            planner.analyze(request("另一个问题"), issue_token)
        assert error.value.retry_after_seconds == 1
        issue_token.assert_not_called()
        return TOKEN

    assert planner.analyze(request("论文"), issue_first) == "结果。"
    assert planner.analyze(request("另一个问题"), issue_token) == "结果。"


def test_existing_grant_cannot_be_overwritten(pi_runtime, issue_token, monkeypatch):
    create, grants, _, prompt = pi_runtime
    monkeypatch.setattr("app.harness.pi_rpc.uuid4", lambda: "existing")
    grants.mkdir(mode=0o700)
    grant = grants / "existing.jsonl"
    grant.write_text("other-turn")
    with pytest.raises(PlannerConfigError):
        create([]).analyze(request("看看"), issue_token)
    assert grant.read_text() == "other-turn"
    assert not prompt.exists()


@pytest.mark.parametrize(("events", "error"), [
    ([tool_start(name="read")], PlannerInvalidOutputError),
    ([tool_start(name="mcp")], PlannerInvalidOutputError),
    ([tool_start("")], PlannerInvalidOutputError),
    ([tool_update()], PlannerInvalidOutputError),
    ([tool_start(), tool_update(name="list_papers")], PlannerInvalidOutputError),
    ([*successful_attempt("first"), tool_start()], PlannerInvalidOutputError),
    ([tool_end()], PlannerInvalidOutputError),
    ([tool_start(), tool_end("unmatched")], PlannerInvalidOutputError),
    ([tool_start(), tool_start()], PlannerInvalidOutputError),
    ([tool_start(), tool_end(is_error=True)], PlannerInvalidOutputError),
    ([tool_start(), END], PlannerInvalidOutputError),
    ([tool_start(str(number)) for number in range(TurnBudget().max_queries + 1)], PlannerInvalidOutputError),
    ([END], PlannerInvalidOutputError),
    ([assistant("answer", reason="unexpected"), END], PlannerInvalidOutputError),
    ([assistant("answer"), END, assistant("extra")], PlannerInvalidOutputError),
    ([assistant("unfinished")], PlannerUnavailableError),
    ([assistant("partial", reason="length"), END], PlannerInvalidOutputError),
    ([assistant(TOKEN, reason="error"), END], PlannerUnavailableError),
    ([None], PlannerInvalidOutputError),
])
def test_invalid_event_removes_private_resources(pi_runtime, issue_token, events, error):
    create, grants, work, _ = pi_runtime
    with pytest.raises(error):
        create(events).analyze(request("论文"), issue_token)
    assert not list(grants.iterdir())
    assert not os.path.exists(work.read_text())


@pytest.mark.parametrize(("events", "error", "diagnostic"), [
    ([assistant("partial", reason="length"), END], PlannerInvalidOutputError, "长度"),
    ([assistant("partial", reason="aborted"), {**END, "aborted": True}], PlannerUnavailableError, "取消"),
    ([{"type": "response", "command": "prompt", "success": False, "error": TOKEN}],
     PlannerUnavailableError, "Pi 请求失败"),
])
def test_model_failure_reports_only_the_stage(pi_runtime, issue_token, events, error, diagnostic, caplog):
    create, _, _, _ = pi_runtime
    with pytest.raises(error, match=diagnostic) as caught:
        create(events).analyze(request("论文"), issue_token)
    assert TOKEN not in str(caught.value) + caplog.text


@pytest.mark.parametrize("delay,status", [(10, 0), (0, 1)])
def test_timeout_and_failure_cleanup(pi_runtime, issue_token, monkeypatch, delay, status):
    create, grants, work, _ = pi_runtime
    monkeypatch.setenv("TEACHER_AGENT_TIMEOUT_SECONDS", "1")
    with pytest.raises(PlannerUnavailableError) as error:
        create([assistant("abandoned"), END], delay=delay, status=status).analyze(request("论文"), issue_token)
    assert TOKEN not in str(error.value)
    assert ("超时" if delay else "连接提前结束") in str(error.value)
    assert not list(grants.iterdir())
    assert not os.path.exists(work.read_text())


@pytest.mark.parametrize("key,value", [
    ("MODE", "retired"), ("MCP_URL", "http://external.example"),
    ("MODEL", ""), ("API_KEY", ""), ("GRANT_DIR", "relative"), ("PI_API", "invalid"),
    ("TIMEOUT_SECONDS", "0"), ("MAX_CONCURRENCY", "-1"), ("QUEUE_TIMEOUT_SECONDS", "-1"),
    ("BASE_URL", "http://external.example"), ("BASE_URL", "https://example.edu?query=1"),
])
def test_pi_rejects_incomplete_configuration(pi_runtime, monkeypatch, key, value):
    create, _, _, _ = pi_runtime
    name = key if key.startswith("PI_") else ("AI_" if key in {"BASE_URL", "MODEL", "API_KEY", "MODE"} else "TEACHER_AGENT_") + key
    monkeypatch.setenv(name, value)
    with pytest.raises(PlannerConfigError):
        create([])


def test_public_grant_directory_fails_before_streaming(pi_runtime, issue_token):
    create, grants, _, prompt = pi_runtime
    grants.mkdir()
    grants.chmod(0o755)
    with pytest.raises(PlannerConfigError):
        create([]).analyze(request("论文"), issue_token)
    issue_token.assert_not_called()
    assert not list(grants.iterdir())
    assert not prompt.exists()


def test_issuance_failure_cleans_up_before_launch(pi_runtime, issue_token):
    create, grants, _, prompt = pi_runtime
    issue_token.side_effect = RuntimeError("issuance failed")
    with pytest.raises(RuntimeError, match="issuance failed"):
        create([]).analyze(request("论文"), issue_token)
    issue_token.assert_called_once_with()
    assert not grants.exists() or not list(grants.iterdir())
    assert not prompt.exists()
