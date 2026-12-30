"""Run each configured CLI against an isolated FastAPI app and a loopback model."""

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import NotRequired, TypedDict

import pytest
from pydantic import TypeAdapter

ROOT = Path(__file__).resolve().parents[3]
METRIC = '<a2ui>\nroot = Metric("r1", "paper_record_count")\n</a2ui>'
REVIEW: dict[str, object] = {"automatic_approval": False, "checks": []}
REPAIR_QUESTION = "查询 REPAIR_TURN"
REJECTED_REPLY = 'INVALID_ANSWER\n<a2ui>\nroot = Metric("r99", "paper_record_count")\n</a2ui>'
CORRECTED_REPLY = f"CORRECTED_REPLY\n{METRIC}"
LEGACY_QUESTION = "查询 LEGACY_JSON_TURN"
LEGACY_REPLY = json.dumps({"blocks": [
    {"type": "Text", "text": "LEGACY_JSON_DRAFT"},
    {"type": "Fact", "run": "r1", "metric": "paper_record_count"},
]})
LEGACY_CORRECTED_REPLY = f"LEGACY_CORRECTED_REPLY\n{METRIC}"
RUN_FEEDBACK = "必须来自本轮工具回执"
draft_sent = Event()
finish_answer = Event()


@pytest.mark.parametrize("mode,binary", [
    pytest.param(mode, os.getenv(mode.upper() + "_BIN"), id=mode) for mode in ("pi", "dsh")
])
@pytest.mark.parametrize("workflow", ["teacher", "review"])
def test_harness_engine(mode, binary, workflow, tmp_path):
    key = mode.upper() + "_BIN"
    if not binary:
        pytest.skip(f"Set {key} to run the real {mode} CLI")
    env = {
        "PATH": os.environ["PATH"], "HOME": str(tmp_path), "PYTHON_DOTENV_DISABLED": "1",
        "AI_MODE": mode, key: str(Path(binary).absolute()),
        "AI_MODEL": "simulated", "AI_API_KEY": "synthetic-key", "AI_ALLOW_INTERNAL_HTTP": "1",
        "AI_API": "openai-completions", "OCR_ENABLED": "0", "MINERU_BASE_URL": "",
    }
    subprocess.run([sys.executable, __file__, workflow], cwd=tmp_path, env=env, check=True, timeout=120)


class ModelMessage(TypedDict):
    role: str
    content: str | list[dict[str, str]]


class ModelCall(TypedDict):
    model: str
    messages: list[ModelMessage]
    tools: NotRequired[list[dict[str, dict[str, str]]]]


def user_text(message: ModelMessage) -> str:
    content = message["content"]
    text = content if isinstance(content, str) else "\n".join(
        part["text"] for part in content if part["type"] == "text"
    )
    return re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.DOTALL).strip()


class Gateway(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(body)
        last = body["messages"][-1]
        question = next(user_text(message) for message in reversed(body["messages"])
                        if message["role"] == "user" and user_text(message))
        delta = {"role": "assistant"}
        reason = "stop"
        if last["role"] == "user" and RUN_FEEDBACK in question:
            delta["content"] = CORRECTED_REPLY
        elif (
            last["role"] == "user"
            and not body.get("tools")
            and "JSON" in question
            and "Express" in question
        ):
            delta["content"] = LEGACY_CORRECTED_REPLY
        elif last["role"] == "tool" and REPAIR_QUESTION in question:
            delta["content"] = REJECTED_REPLY
        elif last["role"] == "tool" and LEGACY_QUESTION in question:
            delta["content"] = LEGACY_REPLY
        elif last["role"] == "tool":
            delta["content"] = f"本轮原文 NATIVE_{len(self.server.calls)}\n{METRIC}"
        elif "REVIEW_SYNTHETIC" in question:
            delta["content"] = json.dumps(REVIEW)
        else:
            name = next(t["function"]["name"] for t in body["tools"]
                        if t["function"]["name"].endswith("summarize_papers"))
            delta["tool_calls"] = [{
                "index": 0, "id": f"synthetic_call_{len(self.server.calls)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps({"year": 2026, "degree": "博士"})},
            }]
            reason = "tool_calls"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunk = {"id": "chatcmpl-synthetic", "model": "simulated", "created": int(time.time()),
                 "object": "chat.completion.chunk"}
        frames = [(delta, None), ({}, reason)]
        streaming = last["role"] == "tool" and len(self.server.calls) == 2
        if streaming:
            frames = [(delta, None), ({"content": "\n记录。"}, None), ({}, reason)]
        for data, finish in frames:
            chunk["choices"] = [{"index": 0, "delta": data, "finish_reason": finish}]
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if streaming and data.get("role"):
                self.wfile.flush()
                draft_sent.set()
                finish_answer.wait(8)
        self.wfile.write(b"data: [DONE]\n\n")


def assert_express_metric(messages: list[dict[str, object]], prose: str, *, trailing_text: bool = False) -> None:
    assert len(messages) == (4 if trailing_text else 3)
    text, metric, data, *remaining = messages
    assert isinstance(text_surface := text["createSurface"], dict)
    assert text_surface["components"] == [{"id": "root", "component": "Text", "text": prose}]
    assert isinstance(metric_surface := metric["createSurface"], dict)
    assert metric_surface["components"] == [{
        "id": "root", "component": "Metric", "run": "r1", "metric": "paper_record_count",
        "value": {"@path": "/results/r1/metrics/paper_record_count"},
    }]
    assert isinstance(update := data["updateDataModel"], dict)
    assert update["surfaceId"] == metric_surface["surfaceId"] and update["path"] == "/results"
    assert update["value"]["r1"]["metrics"]["paper_record_count"] == 3
    if trailing_text:
        assert isinstance(tail_surface := remaining[0]["createSurface"], dict)
        assert tail_surface["components"] == [{"id": "root", "component": "Text", "text": "记录。"}]


def check_review(calls: list[ModelCall]) -> None:
    from app.model_client.requests import job_config, request_submission_review

    os.environ["REVIEW_WORKFLOW"] = "agent"
    payload: dict[str, object] = {"title": "REVIEW_SYNTHETIC", "files": []}
    assert request_submission_review(job_config(), "Only answer in JSON.", payload) == REVIEW
    review, = calls
    assert not review.get("tools")
    assert "REVIEW_SYNTHETIC" in str(review["messages"])
    if os.environ["AI_MODE"] == "pi":
        assert "直接读取本次消息中的 JSON 材料" in str(review["messages"])
        assert "/skill:submission-review" not in str(review["messages"])


def check_teacher(calls: list[ModelCall]) -> None:
    from receipt_trace import ReceiptTrace
    from run_acceptance import api_runtime, harness_environment, login, post, request, seed

    home = Path.cwd()
    db = home / "test.db"
    trace = ReceiptTrace(home, False, "agent")
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        harness = harness_environment()
        for key in harness:
            del os.environ[key]
        sessions = stack.enter_context(api_runtime(home, db, listener, url, harness, trace))
        from app.teacher_agent.contract import ConversationDetail, TurnResponse
        from app.teacher_agent.mcp_tools import TOOL_NAMES

        prefix = "mcp__teacher__" if os.environ["AI_MODE"] == "dsh" else ""
        expected_tools = sorted(prefix + name for name in TOOL_NAMES)
        _, inputs = seed(stack, sessions, db, url)
        teacher, _ = login(stack, url, "teacher", inputs["accounts"]["teacher"])
        root = "/api/v1/teacher-agent/conversations"
        conversation = post(teacher, root, {"domain": "paper", "title": "合成"}, status=201)
        path = f"{root}/{conversation['id']}/turns"
        questions = [f"查询博士论文数量 {tag}" for tag in ("ALPHA", "BETA", "GAMMA")]

        questions[1] += "\u2028第二行\u2029第三行"

        def turn_input(index: int) -> dict[str, object]:
            return {
                "expected_lock_version": index + (3 if index >= 2 else 0),
                "input": {"mode": "natural_language", "message": questions[index]},
            }

        def submit(index: int):
            return request(teacher, "POST", path, headers={"Idempotency-Key": f"turn-{index}"}, json=turn_input(index))

        run_ids = []
        ordinary_messages: list[list[dict[str, object]]] = []
        preview_messages = TypeAdapter(list[dict[str, object]])
        for index in range(3):
            if index == 2:
                for version, change in enumerate([{"title": "合成对话"}, {"status": "archived"}, {"status": "active"}], 2):
                    updated = request(teacher, "PATCH", f"{root}/{conversation['id']}",
                                      json={"expected_lock_version": version, **change})
                    assert updated["lock_version"] == version + 1 and updated["title"] == "合成对话"
            if index == 0:
                with ThreadPoolExecutor() as pool:
                    task = pool.submit(submit, index)
                    try:
                        assert draft_sent.wait(30)
                        deadline = time.monotonic() + 5
                        while True:
                            state = request(teacher, "GET", f"{path}/turn-0/runtime")
                            if state.get("preview", {}).get("surface"):
                                assert_express_metric(
                                    preview_messages.validate_python(state["preview"]["surface"]["messages"]),
                                    "本轮原文 NATIVE_2",
                                )
                                break
                            assert time.monotonic() < deadline, state
                            time.sleep(0.05)
                        assert not task.done()
                        assert state["steps"] == [{"tool": "summarize_papers", "status": "completed"}]
                        assert "query_run_id" not in str(state)
                    finally:
                        finish_answer.set()
                    turn = task.result()
            else:
                turn = submit(index)
            response = TurnResponse.model_validate(turn)
            run_id = response.result.query_run_id
            assert run_id and response.turn.run_ids == [run_id]
            assert response.turn.user_message == questions[index]
            assert response.turn.answer_error is None
            assert response.turn.answer is None
            messages = response.turn.messages
            assert_express_metric(messages, f"本轮原文 NATIVE_{2 * (index + 1)}", trailing_text=index == 0)
            ordinary_messages.append(messages)
            first, second = calls[2 * index:]
            assert "tools" in first
            assert sorted(tool["function"]["name"] for tool in first["tools"]) == expected_tools
            assert second["messages"][-1]["role"] == "tool"
            assert sum(m["role"] == "tool" for m in first["messages"]) == index
            assert first["messages"][-1]["role"] == "user"
            prompts = []
            for message in first["messages"]:
                if message["role"] == "user":
                    prompt = user_text(message)
                    if prompt:
                        prompts.append(json.loads(prompt.rsplit("\n", 1)[-1]))
            assert [p["user_message"] for p in prompts] == questions[:index + 1]
            assert prompts[-1]["history"] == []
            assert not any(previous in str(prompts[-1]) for previous in run_ids)
            assert not re.search(r"turn_[A-Za-z0-9_-]{43}", str((first, second)))
            run_ids.append(run_id)
        assert trace.valid and trace.committed == set(run_ids)
        for index, messages in enumerate(ordinary_messages):
            repeated = TurnResponse.model_validate(submit(index))
            assert repeated.result.query_run_id == run_ids[index]
            assert repeated.turn.user_message == questions[index]
            assert repeated.turn.messages == messages
            assert repeated.turn.model_dump()["steps"] == state["steps"]
        detail = request(teacher, "GET", f"{root}/{conversation['id']}")
        assert [row["user_message"] for row in detail["turns"]] == questions
        assert {key: rows[0]["query_run_id"] for key, rows in detail["earlier_results"].items()} == {
            detail["turns"][i]["id"]: run_ids[i] for i in (0, 1)
        }
        assert all(row["steps"] == state["steps"] for row in detail["turns"])
        assert [row["messages"] for row in detail["turns"]] == ordinary_messages
        log, = (home / "files" / ".agent-sessions").rglob("*.jsonl")
        assert not log.stat().st_mode & 0o077
        assert os.environ.get("AI_API_KEY", harness["AI_API_KEY"]) not in log.read_text()
        assert not re.search(r"turn_[A-Za-z0-9_-]{43}", log.read_text())
        assert len(calls) == 6
        assert trace.calls == trace.receipts == len(set(run_ids)) == 3

        from app.db import QueryConversation, QueryRun

        with sessions() as session:
            turns = session.get(QueryConversation, conversation["id"]).turns_json
            assert [turn["planner_trace"]["mode"] for turn in turns] == [os.environ["AI_MODE"]] * 3
            assert "NATIVE_" not in json.dumps(turns)
            native_ids = [turn["planner_trace"]["native"]["id"] for turn in turns]
            assert native_ids[0] and len(set(native_ids)) == 1
            assert session.query(QueryRun).filter_by(conversation_id=conversation["id"]).count() == 3

        questions.extend([REPAIR_QUESTION, "继续查询博士论文"])
        repaired = TurnResponse.model_validate(submit(3))
        assert repaired.turn.user_message == REPAIR_QUESTION
        assert repaired.turn.answer_error is None
        assert repaired.turn.run_ids == [repaired.result.query_run_id]
        repaired_messages = repaired.turn.messages
        assert_express_metric(repaired_messages, "CORRECTED_REPLY")
        replayed = TurnResponse.model_validate(submit(3)).turn
        assert replayed.user_message == REPAIR_QUESTION
        assert replayed.messages == repaired_messages
        assert trace.calls == 4

        _, draft_call, feedback_call = calls[6:]
        assert not feedback_call.get("tools")
        draft_receipt = draft_call["messages"][-1]
        assert draft_receipt["role"] == "tool" and draft_receipt in feedback_call["messages"]
        assert any(m["role"] == "assistant" and "INVALID_ANSWER" in str(m["content"])
                   for m in feedback_call["messages"])
        feedback = feedback_call["messages"][-1]
        assert feedback["role"] == "user"
        assert all(value in user_text(feedback) for value in (RUN_FEEDBACK, "Metric", "r99", "可用：r1"))
        assert not re.search(r"turn_[A-Za-z0-9_-]{43}", str(feedback_call))
        for call in (calls[0], feedback_call):
            system = str([m["content"] for m in call["messages"] if m["role"] == "system"])
            assert all(name in system for name in ("A2UI Express", "Metric", "BarChart", "DataTable"))
        with sqlite3.connect(db) as connection:
            native_id, = connection.execute(
                "SELECT json_extract(turns_json, '$[3].planner_trace.native.id') FROM query_conversation"
            ).fetchone()
            assert native_id == native_ids[0]
            assert connection.execute(
                "SELECT id FROM query_run WHERE turn_id = ?", (repaired.turn.id,)
            ).fetchall() == [(repaired.result.query_run_id,)]
        submit(4)
        followup = calls[-2]["messages"]
        assert any(m["role"] == "assistant" and "INVALID_ANSWER" in str(m["content"]) for m in followup)
        assert any(m["role"] == "assistant" and "CORRECTED_REPLY" in str(m["content"]) for m in followup)
        assert any(m["role"] == "user" and RUN_FEEDBACK in user_text(m) for m in followup)

        questions.append(LEGACY_QUESTION)
        before_legacy = len(calls)
        legacy = TurnResponse.model_validate(submit(5)).turn
        _, _, legacy_feedback = calls[before_legacy:]
        feedback = legacy_feedback["messages"][-1]
        assert feedback["role"] == "user" and not legacy_feedback.get("tools")
        assert all(term in user_text(feedback) for term in ("JSON", "Express"))
        assert any(m["role"] == "assistant" and "LEGACY_JSON_DRAFT" in str(m["content"])
                   for m in legacy_feedback["messages"])
        assert legacy.answer_error is None and legacy.answer is None, legacy
        assert legacy.user_message == LEGACY_QUESTION
        assert_express_metric(legacy.messages, "LEGACY_CORRECTED_REPLY")
        legacy_detail = ConversationDetail.model_validate(request(teacher, "GET", f"{root}/{conversation['id']}"))
        assert legacy_detail.turns[-1] == TurnResponse.model_validate(submit(5)).turn == legacy
        assert len(calls) == before_legacy + 3

        from app.backup import backup, restore
        from app.main import app

        backup(db, home / "files", home / "bundle")
        restore(home / "bundle", home / "restored")
        app.state.teacher_query_engine.session_root = home / "restored/files/.agent-sessions"
        restored = ConversationDetail.model_validate(request(teacher, "GET", f"{root}/{conversation['id']}"))
        assert [row.user_message for row in restored.turns] == questions
        assert restored.turns[3].messages == repaired_messages
        assert restored.turns[1].messages == ordinary_messages[1]
        questions.append("恢复后继续查询")
        submit(6)
        assert not (home / "restored/files/.agent-sessions").stat().st_mode & 0o077
        restored_context = str(calls[-2]["messages"])
        assert "继续查询博士论文" in restored_context

        with sqlite3.connect(db) as connection:
            revoked_links = connection.execute(
                "UPDATE supervisions SET valid_to = '2000-01-01' WHERE teacher_id = "
                "(SELECT teacher_id FROM query_conversation WHERE id = ?)",
                (repaired.conversation_id,),
            )
            assert revoked_links.rowcount > 0
        revoked = ConversationDetail.model_validate(request(teacher, "GET", f"{root}/{conversation['id']}"))
        assert revoked.turns[3].access_revoked
        assert revoked.turns[3].messages == []
        assert revoked.earlier_results == {} and revoked.latest_results == []
        request(teacher, "POST", path, status=404, headers={"Idempotency-Key": "turn-3"}, json=turn_input(3))


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "fixtures/teacher-agent/acceptance"), str(ROOT / "backend")]
    check = {"teacher": check_teacher, "review": check_review}[sys.argv[1]]
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway:
        calls: list[ModelCall] = []
        gateway.calls = calls
        Thread(target=gateway.serve_forever, daemon=True).start()
        os.environ["AI_BASE_URL"] = f"http://127.0.0.1:{gateway.server_port}/v1"
        try:
            check(calls)
            assert all(call["model"] == "simulated" for call in calls)
        finally:
            gateway.shutdown()
