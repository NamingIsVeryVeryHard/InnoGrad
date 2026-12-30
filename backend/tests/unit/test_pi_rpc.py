import json
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Timer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.harness.contracts import VerifyReceipts
from app.harness.pi_rpc import run_pi
from app.harness.runtime import review_json
from app.teacher_agent.contract import (
    PlannerConfigError, PlannerInvalidOutputError, RetryablePlannerOutputError, TurnBudget,
)
from app.teacher_agent.planner import tool_registry
from app.teacher_agent.turn_control import TurnCancelled, TurnControl


@pytest.fixture
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    executable = tmp_path / "pi"
    executable.write_text(f"#!{sys.executable}\n" + r'''
import json, os, sys, time
from pathlib import Path

root = Path(sys.argv[0]).parent
scenario = json.loads((root / 'scenario').read_text())
command = sys.argv
assert command[1:3] == ['--mode', 'rpc'] and 'PI_ACP_PI_COMMAND' not in os.environ
assert {'--no-builtin-tools', '--no-mcp', '--no-extensions'} <= set(command)
if scenario.get('persistent'):
    assert command[command.index('--session') + 1] == str(root / 'stage/session.jsonl')
    assert Path.cwd() == root / 'work' and '--no-session' not in command
else:
    assert '--no-session' in command and '--session' not in command
assert 'TEACHER_AGENT_API_KEY' not in os.environ and os.environ['AI_API_KEY'] == 'synthetic'
agent = Path(os.environ['PI_CODING_AGENT_DIR'])
if scenario.get('teacher'):
    grant = Path(os.environ['TEACHER_AGENT_GRANT_DIR']) / os.environ['TEACHER_AGENT_GRANT_FILE']
    assert grant.read_text() == 'turn_synthetic' and not grant.stat().st_mode & 0o077
    assert 'turn_synthetic' not in str(command) + str(os.environ)
    assert (agent / 'tools.json').exists()
else:
    assert not any(k.startswith('TEACHER_') for k in os.environ)
    assert not (agent / 'tools.json').exists() and command[command.index('-e') + 1].endswith('pi_no_tools.mjs')

def send(**fields):
    print(json.dumps(fields), flush=True)

def reply(request, success=True, **data):
    send(type='response', command=request['type'], id=request['id'], success=success, data=data)

state = json.loads(next(sys.stdin))
assert state['type'] == 'get_state'
reply(state, model={'provider':'innograd', 'id':scenario.get('model','test')})
if scenario.get('review'):
    assert command.count('--skill') == 1 and '--no-skills' in command
    skill = Path(command[command.index('--skill') + 1])
    assert 'name: submission-review' in skill.read_text()
    lookup = json.loads(next(sys.stdin))
    assert lookup['type'] == 'get_commands'
    reply(lookup, commands=[] if scenario.get('missing_skill') else [dict(name='skill:submission-review',source='skill')])
else:
    assert '--skill' not in command
request = json.loads(next(sys.stdin))
assert request['type'] == 'prompt'
log = root / 'requests'
retry = log.exists()
with log.open('a') as output:
    print(json.dumps([os.environ['HOME'], request['message']]), file=output)
request['id'] = scenario.get('id', request['id'])
reply(request, disposition='started')
send(type='agent_start')
if scenario.get('hang'):
    time.sleep(30)

def message(role, text, **extra):
    return dict(role=role, content=[dict(type='text', text=text)], **extra)

assistant = dict(provider='innograd', model='test', stopReason='stop')
messages = [message('user',request['message'])]
if 'steer' in scenario:
    steer = json.loads(next(sys.stdin))
    assert steer['type'] == 'steer' and steer['message'] == 'follow'
    outcome = scenario['steer']
    if outcome:
        reply(steer, success=outcome!='failed', disposition=outcome)
    if outcome != 'undelivered':
        messages += [message('assistant','old',**assistant), message('user','follow')]
text = 'final'
if scenario.get('review'):
    text = '```json\n{"checks":[]}\n```' if retry else '{'
for update in scenario['updates']:
    send(**update)
assistant.update(scenario.get('assistant',{}))
send(type='agent_end', messages=[*messages,message('assistant',text,**assistant)])
send(type='agent_settled', aborted=False)
''')
    executable.chmod(0o700)
    monkeypatch.setenv('TEACHER_AGENT_API_KEY', 'unrelated')

    def invoke(*updates: object, control: TurnControl | None = None, teacher: bool = False,
               budget: TurnBudget | None = None, verify: VerifyReceipts | None = None,
               token: str | Callable[[], str] = 'turn_synthetic', **scenario: object):
        (tmp_path / 'scenario').write_text(json.dumps(dict(updates=updates, teacher=teacher, **scenario)))
        executable_path = str(executable)
        if scenario.get('review'):
            config = dict(base_url='https://example.invalid', model='test', api_key='synthetic', api='openai-completions')
            return review_json(SimpleNamespace(mode='pi', executable=executable_path, **config), 'system', 'input', 5)
        directory = None
        if scenario.get('persistent'):
            (tmp_path / 'work').mkdir()
            directory = tmp_path / 'stage'
            directory.mkdir()
        return run_pi(
            pi_bin=executable_path, system_prompt='system', prompt='input', timeout_seconds=5,
            base_url='https://example.invalid', model='test', api_key='synthetic', api='openai-completions',
            control=control, session_dir=directory, grants=str(tmp_path / 'grants'),
            mcp_url='http://127.0.0.1/mcp' if teacher else None, token=token if teacher else None,
            budget=(budget or TurnBudget()) if teacher else None, registry=tool_registry() if teacher else None,
            verify_receipts=(verify or unexpected_receipts) if teacher else None,
        )

    def unexpected_receipts(receipts: list[dict[str, object]]) -> None:
        pytest.fail(f"Unexpected receipts: {receipts}")

    return invoke


def tool(identifier='a', *, failed=False, details=None, **fields):
    key = {'toolCallId': identifier, 'toolName': 'summarize_papers'}
    return [
        {**key, 'type': 'tool_execution_start', 'args': {'year': 2026}},
        {**key, 'type': 'tool_execution_end', 'isError': failed, 'result': {'details': details, **fields}},
    ]


RECEIPT = {'run': 'r1', 'query_run_id': 'test-1'}
VALIDATION = tool(failed=True, details={}, content=[{
    'type': 'text', 'text': 'Validation failed for tool "summarize_papers":\ninvalid\n\nReceived arguments:\n{}',
}])


def test_review_retries_format_in_fresh_isolated_session(runtime, tmp_path):
    assert runtime(review=True) == {'checks': []}
    first, retry = map(json.loads, (tmp_path / 'requests').read_text().splitlines())
    assert first[0] != retry[0] and not any(Path(record[0]).exists() for record in (first, retry))
    assert first[1] == '/skill:submission-review input' and retry[1].startswith(first[1]) and 'JSON' in retry[1]


@pytest.mark.parametrize('scenario', [{'id': 99}, {'updates': tool(details=RECEIPT)}])
def test_review_rejects_protocol_errors_without_retry(runtime, tmp_path, scenario):
    with pytest.raises(ValueError):
        runtime(*scenario.pop('updates', []), review=True, **scenario)
    assert len((tmp_path / 'requests').read_text().splitlines()) == 1


def test_verifies_only_completed_queries_and_cleans_grants(runtime, tmp_path):
    receipts = []
    assert runtime(*VALIDATION, *tool('b', details=RECEIPT), teacher=True, verify=receipts.append) == 'final'
    assert receipts == [[RECEIPT]] and not list((tmp_path / 'grants').iterdir())


@pytest.mark.parametrize('updates', [
    tool(details=RECEIPT)[:-1], tool(details=RECEIPT)[1:], tool(failed=True, details=RECEIPT),
    tool(details=RECEIPT, isError=True), tool(failed=True, details={}), tool(details={'run': 'r2'}),
    VALIDATION, tool(details=RECEIPT) + tool('b', details={'run': 'r2', 'query_run_id': 'test-2'}),
])
def test_rejects_bad_receipts_and_budget_overruns(runtime, tmp_path, updates):
    with pytest.raises(PlannerInvalidOutputError):
        runtime(*updates, teacher=True, budget=TurnBudget(max_queries=1, max_tool_retries=0))
    assert not list((tmp_path / 'grants').iterdir())


def test_requires_private_grant_directory(runtime, tmp_path):
    (tmp_path / 'grants').mkdir()
    (tmp_path / 'grants').chmod(0o755)
    issue = MagicMock(return_value='turn_synthetic')
    with pytest.raises(PlannerConfigError):
        runtime(teacher=True, token=issue)
    issue.assert_not_called()


@pytest.mark.parametrize('outcome', ['queued', 'failed', 'started', 'undelivered', None])
def test_only_acknowledged_and_delivered_steering_counts(runtime, outcome):
    control = TurnControl(("user", "session", "key"), "scope", "question", MagicMock(claimed=None, steering=[]))
    control.start()
    control.update('steer', 'follow')
    if outcome == 'queued':
        assert runtime(control=control, steer=outcome) == 'final'
        assert control.delivered == 1 and control.status == 'waiting'
    else:
        with pytest.raises(RetryablePlannerOutputError):
            runtime(control=control, steer=outcome)
        assert control.delivered == 0


def test_native_session_uses_stable_work_directory(runtime):
    assert runtime(persistent=True) == 'final'


@pytest.mark.parametrize('scenario', [
    {'model': 'fallback'}, {'assistant': {'model': 'fallback'}},
    {'assistant': {'provider': 'other'}}, {'assistant': {'stopReason': 'length'}},
])
def test_rejects_fallback_and_truncated_output(runtime, scenario):
    with pytest.raises(PlannerInvalidOutputError):
        runtime(**scenario)


def test_stop_terminates_blocked_agent_and_revokes_grant(runtime, tmp_path):
    control = TurnControl(("user", "session", "key"), "scope", "question", MagicMock(claimed=None, steering=[]))
    timer = Timer(0.3, control.cancelled.set)
    timer.start()
    try:
        with pytest.raises(TurnCancelled):
            runtime(teacher=True, control=control, hang=True)
    finally:
        timer.cancel()
    assert not list((tmp_path / 'grants').iterdir())
    assert not Path(json.loads((tmp_path / 'requests').read_text())[0]).exists()


def test_review_rejects_auth_failure_without_retry(runtime: Callable[..., object], tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        runtime(review=True, assistant={"stopReason": "error", "errorMessage": "401 unauthorized"})
    assert len((tmp_path / "requests").read_text().splitlines()) == 1


def test_review_requires_registered_skill(runtime: Callable[..., object], tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        runtime(review=True, missing_skill=True)
    assert not (tmp_path / "requests").exists()
