"""Run each configured CLI against an isolated FastAPI app and a loopback model."""

import json
import os
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

import pytest

ROOT = Path(__file__).resolve().parents[3]
FACT = {"type": "Fact", "run": "r1", "metric": "paper_record_count"}
REVIEW = {"automatic_approval": False, "checks": []}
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


class Gateway(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(body)
        last = body["messages"][-1]
        delta = {"role": "assistant"}
        reason = "stop"
        if "REPAIR_TURN" in str(body["messages"]) and not body.get("tools"):
            delta["content"] = json.dumps({"blocks": [FACT, {"type": "Text", "text": "CORRECTED_REPLY"}]})
        elif last["role"] == "tool" and "REPAIR_TURN" in str(body["messages"][-3:]) and len(self.server.calls) == 8:
            delta["content"] = "INVALID_ANSWER"
        elif last["role"] == "tool":
            delta["content"] = json.dumps({"blocks": [FACT], "surfaces": [
                {"component": "Text", "text": f"本轮原文 NATIVE_{len(self.server.calls)}"},
            ]})
        elif "REVIEW_SYNTHETIC" in str(last):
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
            content = json.loads(delta["content"])
            content["blocks"] = [{"type": "Text", "text": "共"}, FACT, {"type": "Text", "text": "条记录。"}]
            prefix, suffix = json.dumps(content, ensure_ascii=False).split("记录。")
            frames = [({"role": "assistant", "content": prefix}, None),
                      ({"content": "记录。" + suffix}, None), ({}, reason)]
        for data, finish in frames:
            chunk["choices"] = [{"index": 0, "delta": data, "finish_reason": finish}]
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if streaming and data.get("role"):
                self.wfile.flush()
                draft_sent.set()
                finish_answer.wait(8)
        self.wfile.write(b"data: [DONE]\n\n")


def check_review(calls):
    from app.model_client.requests import job_config, request_submission_review

    os.environ["REVIEW_WORKFLOW"] = "agent"
    payload = {"title": "REVIEW_SYNTHETIC", "files": []}
    assert request_submission_review(job_config(), "Only answer in JSON.", payload) == REVIEW
    review, = calls
    assert not review.get("tools")
    assert "REVIEW_SYNTHETIC" in str(review["messages"])


def check_teacher(calls):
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
        _, inputs = seed(stack, sessions, db, url)
        teacher, _ = login(stack, url, "teacher", inputs["accounts"]["teacher"])
        root = "/api/v1/teacher-agent/conversations"
        conversation = post(teacher, root, {"domain": "paper", "title": "合成"}, status=201)
        path = f"{root}/{conversation['id']}/turns"
        questions = [f"查询博士论文数量 {tag}" for tag in ("ALPHA", "BETA", "GAMMA")]

        questions[1] += "\u2028第二行\u2029第三行"

        def submit(index):
            return request(teacher, "POST", path, headers={"Idempotency-Key": f"turn-{index}"}, json={
                "expected_lock_version": index + (3 if index >= 2 else 0),
                "input": {"mode": "natural_language", "message": questions[index]},
            })

        run_ids = []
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
                            if state.get("preview", {}).get("text") == "共3条":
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
            run_id = turn["result"]["query_run_id"]
            assert turn["turn"]["run_ids"] == [run_id]
            assert turn["turn"]["answer_error"] is None
            fact, = [block for block in turn["turn"]["answer"]["blocks"] if block["type"] == "Fact"]
            assert {key: fact[key] for key in FACT} == FACT, fact
            metrics = {m["key"]: m["value"] for m in turn["result"]["summary"]["metrics"]}
            assert metrics[fact["metric"]] == 3
            first, second = calls[2 * index:]
            assert len(first["tools"]) == 10
            assert second["messages"][-1]["role"] == "tool"
            assert sum(m["role"] == "tool" for m in first["messages"]) == index
            assert first["messages"][-1]["role"] == "user"
            prompts = []
            for message in first["messages"]:
                if message["role"] == "user":
                    content = message["content"]
                    prompt = content[0]["text"] if isinstance(content, list) else content
                    prompts.append(json.loads(prompt.rsplit("\n", 1)[-1]))
            assert [p["user_message"] for p in prompts] == questions[:index + 1]
            assert prompts[-1]["history"] == []
            assert not any(previous in str(prompts[-1]) for previous in run_ids)
            assert not re.search(r"turn_[A-Za-z0-9_-]{43}", str((first, second)))
            run_ids.append(run_id)
        assert trace.valid and trace.committed == set(run_ids)
        repeated = submit(1)
        assert repeated["result"]["query_run_id"] == run_ids[1]
        assert repeated["turn"]["answer"]["surfaces"][0]["text"] == "本轮原文 NATIVE_4"
        detail = request(teacher, "GET", f"{root}/{conversation['id']}")
        assert [row["user_message"] for row in detail["turns"]] == questions
        assert {key: rows[0]["query_run_id"] for key, rows in detail["earlier_results"].items()} == {
            detail["turns"][i]["id"]: run_ids[i] for i in (0, 1)
        }
        assert all(row["steps"] == state["steps"] for row in detail["turns"])
        assert repeated["turn"]["steps"] == state["steps"]
        assert [row["answer"]["surfaces"][0]["text"] for row in detail["turns"]] == [
            f"本轮原文 NATIVE_{count}" for count in (2, 4, 6)
        ]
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

        questions.extend(["查询 REPAIR_TURN", "继续查询博士论文"])
        repaired = submit(3)["turn"]["answer"]
        assert repaired["blocks"][-1]["text"] == "CORRECTED_REPLY"
        assert submit(3)["turn"]["answer"] == repaired
        assert not calls[-1].get("tools")
        submit(4)
        context = str(calls[-2]["messages"])
        assert "CORRECTED_REPLY" in context and "INVALID_ANSWER" not in context

        from app.backup import backup, restore
        from app.main import app

        backup(db, home / "files", home / "bundle")
        restore(home / "bundle", home / "restored")
        app.state.teacher_query_engine.session_root = home / "restored/files/.agent-sessions"
        restored = request(teacher, "GET", f"{root}/{conversation['id']}")
        assert restored["turns"][3]["answer"] == repaired
        assert restored["turns"][1]["answer"] == repeated["turn"]["answer"]
        questions.append("恢复后继续查询")
        submit(5)
        assert "继续查询博士论文" in str(calls[-2]["messages"])
        assert "INVALID_ANSWER" not in str(calls[-2]["messages"])


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "fixtures/teacher-agent/acceptance"), str(ROOT / "backend")]
    check = {"teacher": check_teacher, "review": check_review}[sys.argv[1]]
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as gateway:
        gateway.calls = []
        Thread(target=gateway.serve_forever, daemon=True).start()
        os.environ["AI_BASE_URL"] = f"http://127.0.0.1:{gateway.server_port}/v1"
        try:
            check(gateway.calls)
            assert all(call["model"] == "simulated" for call in gateway.calls)
        finally:
            gateway.shutdown()
