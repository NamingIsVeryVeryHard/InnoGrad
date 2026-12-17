import json
from dataclasses import replace

import pytest

from app.harness.native import NativeSession, read_turn
from app.model_client.settings import RuntimeSettings
from app.teacher_agent.contract import PlannerInvalidOutputError


PI = RuntimeSettings("https://example.invalid/v1", "model", "test", "pi", "pi", "openai-completions", False)
SID = "11111111-1111-4111-8111-111111111111"


def append(directory, answer, mode="pi"):
    file = directory / "session.jsonl"
    if mode == "dsh":
        file = directory / "sessions" / "project" / SID / "session.v4.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    message = {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "private"}, {"type": "text", "text": answer},
    ]}
    with file.open("a") as out:
        if not out.tell():
            print(json.dumps({"type": "session", "id": SID, "version": 3 if mode == "pi" else 4}), file=out)
        record = ({"type": "assistant/message", "data": {"message": message}} if mode == "dsh"
                  else {"type": "message", "message": message})
        print(json.dumps(record), file=out)


@pytest.mark.parametrize("mode", ["pi", "dsh"])
def test_engine_owns_history_and_only_committed_turns_resume(tmp_path, mode):
    runtime = replace(PI, mode=mode)
    key = (tmp_path, "teacher", "teacher-id", "chat", "scope")
    with NativeSession(*key, None) as first:
        directory = first.prepare(runtime)
        append(directory, "alpha", mode)
        checkpoint = first.capture("alpha")
        first.publish()
    with NativeSession(*key, checkpoint) as aborted:
        directory = aborted.prepare(runtime)
        assert aborted.previous_id == SID
        append(directory, "aborted", mode)
    with NativeSession(*key, checkpoint) as next_turn:
        directory = next_turn.prepare(runtime)
        prior, = directory.rglob("*.jsonl")
        assert "alpha" in prior.read_text() and "aborted" not in prior.read_text()
        append(directory, "beta", mode)
        latest = next_turn.capture("beta")
        next_turn.publish()
    assert read_turn(*key, checkpoint) == (None, "alpha")
    assert read_turn(*key, latest) == (None, "beta")
    for index in (1, 2, 3, 4):
        changed = (*key[:index], "other", *key[index + 1:])
        assert read_turn(*changed, latest) is None
        with NativeSession(*changed, latest) as fresh:
            assert not list(fresh.prepare(runtime).rglob("*.jsonl"))
    with NativeSession(*key, latest) as switched:
        switched.prepare(replace(runtime, base_url="https://other.invalid"))
        assert switched.previous_id is None


def test_native_log_mismatch_is_rejected_before_resume(tmp_path):
    key = (tmp_path, "teacher", "teacher-id", "chat", "scope")
    with NativeSession(*key, None) as first:
        append(first.prepare(PI), "original")
        checkpoint = first.capture("original")
        first.publish()
    log, = tmp_path.rglob("*.jsonl")
    log.write_bytes(log.read_bytes().replace(b"original", b"tampered"))
    assert read_turn(*key, checkpoint) is None
    with NativeSession(*key, checkpoint) as next_turn, pytest.raises(PlannerInvalidOutputError):
        next_turn.prepare(PI)
