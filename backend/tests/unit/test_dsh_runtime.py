import json
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Timer
from unittest.mock import MagicMock

import pytest

from app.harness.contracts import ToolRegistry, VerifyReceipts
from app.harness.dsh import run_dsh
from app.teacher_agent.contract import PlannerConfigError, PlannerInvalidOutputError, PlannerUnavailableError, TurnBudget
from app.teacher_agent.planner import tool_registry
from app.teacher_agent.turn_control import TurnCancelled, TurnControl


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ambient-secret")
    monkeypatch.setenv("NODE_OPTIONS", "ambient-options")
    executable = tmp_path / "dsh"
    executable.write_text(f"#!{sys.executable}\n" + r'''
import json, os, sys, time
from pathlib import Path

def send(**fields):
    print(json.dumps(dict(jsonrpc='2.0', **fields)), flush=True)

log = Path(sys.argv[0]).with_name('requests')
with log.open('a') as output:
    print(json.dumps([os.getcwd(), dict(os.environ), sys.argv]), file=output)
scenario = json.loads(log.with_name('scenario').read_text())
for line in sys.stdin:
    request = json.loads(line)
    with log.open('a') as output:
        print(line.strip(), file=output)
    i = request['id']
    method = request['method']
    if method == 'initialize':
        send(id=i, result={'protocolVersion': 1})
    if method == 'session/new':
        target = scenario.get('target', ['innograd', os.environ['INNOGRAD_MODEL']])
        send(id=i, result={'sessionId': 'test', 'configOptions': [{'id': 'model', 'currentValue': json.dumps(target)}]})
    if method == 'session/prompt':
        if scenario.get('hang'):
            time.sleep(30)
        if scenario.get('oversize'):
            print('x' * 9000000, flush=True)
        for update in scenario['updates']:
            send(method='session/update', params={'sessionId': scenario.get('sid', 'test'), 'update': update})
        send(id=scenario.get('response_id', i), result={'stopReason': scenario.get('stop', 'end_turn')})
        if scenario.get('late'):
            send(method='session/update', params={'sessionId': 'test', 'update': scenario['updates'][0]})
    if method == 'session/close':
        if scenario.get('disconnect_on_close'):
            break
        send(id=i, result={})
''')
    executable.chmod(0o700)

    def invoke(*updates: object, scenario: dict[str, object] | None = None,
               registry: ToolRegistry | None = None, budget: TurnBudget | None = None,
               mcp_url: str | None = None, token: str | None = None, control: TurnControl | None = None,
               verify_receipts: VerifyReceipts | None = None, timeout_seconds: float = 5) -> str:
        (tmp_path / "scenario").write_text(json.dumps({"updates": updates, **(scenario or {})}))
        return run_dsh(
            base_url="https://example.invalid/v1", model="model-1", api_key="synthetic-key",
            system_prompt="synthetic-system", prompt="synthetic-input", dsh_bin=str(executable),
            api="openai-completions", registry=registry, timeout_seconds=timeout_seconds,
            budget=budget, mcp_url=mcp_url, token=token, control=control, verify_receipts=verify_receipts,
        )

    return invoke


def message(text):
    return {"sessionUpdate": "agent_message_chunk", "messageId": "answer", "content": {"type": "text", "text": text}}


def call(identifier="a", **kwargs):
    return {"sessionUpdate": "tool_call", "toolCallId": identifier, "status": "in_progress",
            "title": "mcp__teacher__summarize_papers", "rawInput": {"year": 2026}, **kwargs}


def result(identifier="a", *, failed=False, **details):
    text = ("Error: " if failed else "") + json.dumps(details)
    return {"sessionUpdate": "tool_call_update", "toolCallId": identifier,
            "status": "failed" if failed else "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": text}}]}


TEACHER = {"mcp_url": "http://127.0.0.1/mcp", "token": "synthetic-mcp-token", "budget": TurnBudget(),
           "registry": tool_registry()}
RECEIPT = {"run": "r1", "query_run_id": "test-1"}


def test_review_uses_fresh_private_home_and_no_tools(runtime, tmp_path):
    for _ in range(2):
        assert runtime(message("ab"), message("cd")) == "abcd"
    records = [json.loads(line) for line in (tmp_path / "requests").read_text().splitlines()]
    assert records[0][0] != records[5][0]
    for home, env, command in records[::5]:
        assert home == env["HOME"] and not Path(home).exists()
        assert Path(env["DSH_HOME"]).is_relative_to(home)
        assert "DEEPSEEK_API_KEY" not in env and "ambient-options" not in env.values()
        assert env["DSH_SYSTEM_PROMPT"] == "synthetic-system"
        assert env["INNOGRAD_KEY"] == "synthetic-key" and "synthetic-key" not in str(command)
    assert records[2]["params"]["mcpServers"] == []
    assert records[3]["params"]["prompt"] == [{"type": "text", "text": "synthetic-input"}]
    with pytest.raises(PlannerInvalidOutputError):
        runtime(call(), message("unsafe"))


def test_teacher_binds_grant_and_verifies_only_successful_receipts(runtime, tmp_path):
    receipts = []
    control = TurnControl(("user", "session", "key"), "scope", "question", MagicMock(claimed=None, steering=[]))
    answer = runtime(message("draft"), call(), result(failed=True, code="RETRYABLE_TOOL_INPUT"),
                     call("b"), result("b", **RECEIPT), message("final"), **TEACHER,
                     control=control, verify_receipts=receipts.append)
    assert answer == "final" and receipts == [[RECEIPT]]
    assert control.tools == ["summarize_papers", "summarize_papers"]
    records = [json.loads(line) for line in (tmp_path / "requests").read_text().splitlines()]
    assert records[2]["params"]["mcpServers"] == [{
        "name": "teacher", "type": "http", "url": TEACHER["mcp_url"],
        "headers": [{"name": "Authorization", "value": "Bearer synthetic-mcp-token"}],
    }]
    assert str(TEACHER["token"]) not in str(records[0])


def test_completed_turn_verifies_receipts_even_if_agent_disconnects_on_close(runtime):
    receipts = []
    answer = runtime(call(), result(**RECEIPT), message("final"), **TEACHER,
                     scenario={"disconnect_on_close": True}, verify_receipts=receipts.append)
    assert answer == "final"
    assert receipts == [[RECEIPT]]


def test_teacher_requires_receipt_verification_even_if_no_tools_called(runtime):
    with pytest.raises(PlannerConfigError):
        runtime(message("answer"), **TEACHER)
    receipts = []
    assert runtime(message("answer"), **TEACHER, verify_receipts=receipts.append) == "answer"
    assert receipts == [[]]


@pytest.mark.parametrize("updates", [
    [call(title="mcp__other__summarize_papers")], [call(title="mcp__teacher__bash")],
    [call(), call()], [call()], [result(**RECEIPT)], [call(), result("b", **RECEIPT)],
    [call(), result(run="r2", query_run_id="wrong")], [call(), result(failed=True, **RECEIPT)],
    [call(rawInput={"bad": True}), result(**RECEIPT)], [call(), result(failed=True, code="unknown")],
    [call(), result(**RECEIPT), call("b"), result("b", run="r2", query_run_id="test-1")],
])
def test_teacher_rejects_untrusted_or_inconsistent_events(runtime, updates):
    receipts = []
    with pytest.raises(PlannerInvalidOutputError):
        runtime(*updates, message("final"), **TEACHER, verify_receipts=receipts.append)
    assert not receipts


@pytest.mark.parametrize("updates", [
    [call(), result(**RECEIPT), call("b"), result("b", run="r2", query_run_id="test-2")],
    [call(), result(failed=True, code="RETRYABLE_TOOL_INPUT")],
])
def test_teacher_enforces_query_and_retry_budgets(runtime, updates):
    options = {**TEACHER, "budget": TurnBudget(max_queries=1, max_tool_retries=0)}
    with pytest.raises(PlannerInvalidOutputError):
        runtime(*updates, message("final"), **options, verify_receipts=pytest.fail)


@pytest.mark.parametrize("scenario", [
    {"target": ["wrong", "model-1"]}, {"target": ["innograd", "other"]}, {"sid": "wrong"},
    {"response_id": 2}, {"stop": "max_tokens"}, {"late": True}, {"oversize": True},
])
def test_rejects_invalid_or_misrouted_responses(runtime, scenario):
    with pytest.raises(PlannerInvalidOutputError):
        runtime(message("answer"), scenario=scenario)


def test_timeout_and_cancellation_clean_up_home(runtime, tmp_path):
    with pytest.raises(PlannerUnavailableError):
        runtime(scenario={"hang": True}, timeout_seconds=0.3)
    control = TurnControl(("user", "session", "key"), "scope", "question", MagicMock(claimed=None, steering=[]))
    timer = Timer(0.3, control.cancelled.set)
    timer.start()
    try:
        with pytest.raises(TurnCancelled):
            runtime(scenario={"hang": True}, control=control)
    finally:
        timer.cancel()
    homes = [json.loads(line)[0] for line in (tmp_path / "requests").read_text().splitlines() if line.startswith("[")]
    assert len(homes) == 2 and all(not Path(home).exists() for home in homes)
