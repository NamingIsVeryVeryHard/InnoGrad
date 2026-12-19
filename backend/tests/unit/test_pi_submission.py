import json
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from app.assessments.agent import request_structured
from app.model_client.requests import (
    assessment_headers,
    job_config,
    material_model_config,
    request_submission_review,
)
from app.submissions import review


def install_pi_rpc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[Any],
    *,
    token: str | None = None,
    delay: float = 0,
    status: int = 0,
    review_skill: bool = True,
) -> None:
    executable = tmp_path / "pi"
    monkeypatch.setenv("PI_BIN", str(executable))
    executable.write_text(f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path

root = Path(__file__).parent
env = os.environ
agent = Path(env['PI_CODING_AGENT_DIR'])
args = sys.argv
system = args[args.index('--system-prompt') + 1]
(root / 'system').write_text(system)
(root / 'work').write_text(str(Path.cwd()))
assert not set(env).intersection(['TEACHER_AGENT_API_KEY', 'NODE_OPTIONS', 'MCP_DIRECT_TOOLS', 'TEACHER_AGENT_MCP_ADAPTER'])
assert set(['--no-extensions', '--no-builtin-tools', '--no-mcp', '--no-context-files', '--no-skills']) <= set(args)
assert '--extension' not in args
assert args.count('-e') == 1 and '--no-session' in args and '--session' not in args
assert args[args.index('--mode') + 1] == 'rpc' and '-p' not in args
assert Path(args[0]).samefile(root / 'pi')
assert args[args.index('--provider') + 1] == 'innograd'
extension = Path(args[args.index('-e') + 1])
assert extension.is_file()
assert not (agent / 'mcp-adapter.json').exists()
provider, = json.loads((agent / 'models.json').read_text())['providers'].values()
assert provider['apiKey'] == '$AI_API_KEY'
assert env['AI_API_KEY'] == {os.environ.get('AI_API_KEY')!r}
assert env['AI_API_KEY'] not in str(args)
model = provider['models'][0]['id']
assert args[args.index('--model') + 1] == model
(root / 'provider').write_text(json.dumps(provider))
token = {token!r}
if token:
    assert '--skill' not in args
    assert extension == Path({str(Path(__file__).resolve().parents[2])!r}) / 'skills/teacher-query-planner/extensions/teacher-query-planner.ts'
    assert token not in str(env) + str(args)
    assert env['TEACHER_AGENT_MCP_URL'] == 'http://127.0.0.1/mcp'
    grant = Path(env['TEACHER_AGENT_GRANT_DIR']) / env['TEACHER_AGENT_GRANT_FILE']
    assert grant.read_text() == token and grant.stat().st_mode & 0o777 == 0o600
    assert grant.parent.stat().st_mode & 0o777 == 0o700
    (root / 'tools.json').write_bytes((agent / 'tools.json').read_bytes())
else:
    assert extension.name == 'pi_no_tools.mjs'
    assert 'TEACHER_AGENT_GRANT_DIR' not in env and 'TEACHER_AGENT_MCP_URL' not in env
    assert not (agent / 'tools.json').exists()

def receive(command):
    request = json.loads(sys.stdin.readline())
    assert request['type'] == command
    return request

def send(event):
    print(json.dumps(event), flush=True)

def reply(request, data):
    send(dict(type='response', id=request['id'], command=request['type'], success=True, data=data))

reply(receive('get_state'), dict(model=dict(provider='innograd', id=model)))
assert args.count('--skill') == int({review_skill!r})
if {review_skill!r}:
    reply(receive('get_commands'),dict(commands=[dict(name='skill:submission-review',source='skill')]))
request = receive('prompt')
prompt = request['message']
assert not token or token not in prompt
(root / 'prompt').write_text(prompt)
print(token, file=sys.stderr, flush=True)
time.sleep({delay})
if {status}:
    sys.exit({status})
events = {events!r}
if events and isinstance(events[0], dict) and events[0].get('type') == 'response':
    send(dict(events[0], id=request['id']))
    sys.exit()
reply(request, dict(disposition='started'))
send(dict(type='agent_start'))
messages = [dict(role='user', content=[dict(type='text', text=prompt)])]
for event in events:
    if isinstance(event, dict) and event['type'] == 'message_end':
        event['message'].update(provider='innograd', model=model)
        messages.append(event['message'])
    if isinstance(event, dict) and event['type'] == 'agent_settled':
        print(json.dumps(dict(type='agent_end', messages=messages)))
    print(json.dumps(event))
sys.stdout.flush()
""")
    executable.chmod(0o700)


def assistant(*parts, reason="stop"):
    return {"type": "message_end", "message": {
        "role": "assistant", "stopReason": reason,
        "content": [{"type": "text", "text": text} for text in parts],
    }}


END = {"type": "agent_settled", "aborted": False}


@pytest.fixture
def pi_env(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("AI_BASE_URL", "https://review.test/v1/")
    monkeypatch.setenv("AI_MODEL", "review-model")
    monkeypatch.setenv("AI_API_KEY", "synthetic-review-key")
    install_pi_rpc(tmp_path, monkeypatch, [])
    monkeypatch.setenv("PI_API", "openai-responses")
    monkeypatch.setenv("TEACHER_AGENT_API_KEY", "synthetic-teacher-key")
    monkeypatch.setenv("TEACHER_AGENT_PI_BIN", "teacher-pi")
    monkeypatch.setenv("TEACHER_AGENT_PI_API", "teacher-api")


def test_one_pi_configuration_for_both_roles(pi_env, monkeypatch):
    from app.teacher_agent.planner import teacher_agent_config

    monkeypatch.setenv("TEACHER_AGENT_BASE_URL", "https://retired.invalid")
    monkeypatch.setenv("TEACHER_AGENT_MODEL", "retired")
    monkeypatch.setenv("TEACHER_AGENT_MCP_URL", "http://localhost/mcp")
    teacher, key = teacher_agent_config()
    review = job_config()
    assert teacher.base_url == review["base_url"] == "https://review.test/v1"
    assert teacher.model == review["model"] == "review-model"
    assert teacher.api == review["api"] == "openai-responses"
    assert teacher.executable == os.environ["PI_BIN"]
    assert key == "synthetic-review-key"
    assert key not in repr(teacher) + repr(review)


def test_pi_submission_resolves_evidence_without_approval(
    pi_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = job_config()
    assert "synthetic-" not in json.dumps(config)
    block = dict(
        file_id="proof", page_number=1, paragraph_id=None, text="合成竞赛一等奖"
    )
    monkeypatch.setattr(review, "parse_file", Mock(return_value=([block], [])))

    answer = {"checks": [{
        "rule_id": "award",
        "conclusion": "compliant",
        "severity": "info",
        "explanation": "奖项一致",
        "evidence": [{"source_id": "S1"}],
    }]}
    install_pi_rpc(tmp_path, monkeypatch, [assistant(json.dumps(answer)), END])
    pack = {
        "version_id": "v1",
        "files": [{"id": "proof", "name": "proof.pdf"}],
        "snapshot": {"form": {}, "requirements": {"kind": "competition"}},
    }
    result = review.analyze(pack, config, tmp_path)
    provider = json.loads((tmp_path / "provider").read_text())
    assert provider["baseUrl"] == "https://review.test/v1"
    assert provider["models"][0]["id"] == "review-model"
    assert provider["api"] == "openai-responses"
    assert "不作正式审批" in (tmp_path / "system").read_text()
    prompt = (tmp_path / "prompt").read_text()
    assert prompt.startswith("/skill:submission-review ")
    payload = json.loads(prompt.split(" ", 1)[1])
    assert payload["blocks"] == [{**block, "source_id": "S1"}]
    assert payload["kind"] == "competition"
    assert not Path((tmp_path / "work").read_text()).exists()
    assert result["automatic_approval"] is False
    check = next(item for item in result["checks"] if item["rule_id"] == "award")
    assert check["evidence"][0]["quote"] == block["text"]


@pytest.mark.parametrize("name", ["AI_MODE", "AI_BASE_URL", "AI_MODEL", "PI_API"])
def test_pi_job_cannot_change_provider(pi_env, monkeypatch, name, tmp_path):
    config = job_config()
    monkeypatch.setenv(name, "chat" if name == "AI_MODE" else "changed")
    with pytest.raises(ValueError):
        request_submission_review(config, "核验", {})
    assert not (tmp_path / "work").exists()


def test_pi_has_no_fallback(pi_env, monkeypatch, tmp_path):
    config = job_config()
    config["timeout_seconds"] = 1
    install_pi_rpc(tmp_path, monkeypatch, [], delay=10)
    with pytest.raises(TimeoutError):
        request_submission_review(config, "核验", {})
    assert (tmp_path / "prompt").exists()
    assert not Path((tmp_path / "work").read_text()).exists()
    monkeypatch.delenv("AI_API_KEY")
    with pytest.raises(ValueError):
        request_submission_review(config, "核验", {})
    with pytest.raises(ValueError):
        job_config()


@pytest.mark.parametrize("answer", ["[]", '{"score": NaN}', "synthetic-review-key"])
def test_pi_rejects_invalid_review_without_exposing_output(pi_env, monkeypatch, tmp_path, answer, caplog):
    install_pi_rpc(tmp_path, monkeypatch, [assistant(answer), END])
    with pytest.raises(ValueError) as caught:
        request_submission_review(job_config(), "核验", {})
    assert "synthetic-review-key" not in str(caught.value) + caplog.text
    assert (tmp_path / "prompt").exists()
    assert not Path((tmp_path / "work").read_text()).exists()


def test_pi_assessments_use_the_model_without_ordinary_review_instructions(
    pi_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for prefix in ("MODEL", "MATERIAL_MODEL", "ASSESSMENT_MODEL"):
        for suffix in ("NAME", "BASE_URL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}_{suffix}", raising=False)
    assert material_model_config() is None
    scoring = job_config(ordinary=False)
    assert scoring == job_config()
    install_pi_rpc(
        tmp_path,
        monkeypatch,
        [assistant('{"research_source_ids":["R0001"]}'), END],
        review_skill=False,
    )
    payload = {"sources": [{"source_id": "R0001", "text": "项目已上线"}]}
    assert request_structured(scoring, payload, "科研评分") == {
        "research_source_ids": ["R0001"]
    }
    assert json.loads((tmp_path / "prompt").read_text()) == payload
    assert (tmp_path / "system").read_text() == "科研评分"
    assert json.loads((tmp_path / "provider").read_text())["api"] == "openai-responses"


def test_pi_dedicated_scoring_uses_its_own_key(
    pi_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ASSESSMENT_MODEL_API_KEY", raising=False)
    monkeypatch.setenv("ASSESSMENT_MODEL_BASE_URL", "https://score.test")
    monkeypatch.setenv("ASSESSMENT_MODEL_NAME", "score")
    scoring = job_config(ordinary=False)
    assert scoring["mode"] == "chat"
    assert assessment_headers(scoring) == {}
    monkeypatch.setenv("ASSESSMENT_MODEL_API_KEY", "synthetic-score-key")
    assert assessment_headers(scoring) == {
        "Authorization": "Bearer synthetic-score-key"
    }
