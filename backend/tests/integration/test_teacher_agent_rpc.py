import json
import os
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from httpx import Client, Response

import test_workflow
from app.db import Supervision
from app.teacher_agent.planner import build_planner
from sqlalchemy import select
from test_workflow import post

env = test_workflow.env
ROOT = "/api/v1/teacher-agent/conversations"
WorkflowEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]
Rpc = tuple[dict[str, Client], Path]


@pytest.fixture
def rpc(env: WorkflowEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rpc]:
    app, clients, _ = env
    executable = tmp_path / "pi"
    log = tmp_path / "commands"
    executable.write_text(f'#!{sys.executable}\nlog={str(log)!r}\n' + r'''
import hashlib, json, os, sys, time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

session = Path(sys.argv[sys.argv.index('--session') + 1])
messages = []

def send(**event):
    print(json.dumps(event), flush=True)

def reply(**data):
    send(type='response', id=body['id'], command=cmd, success=True, data=data)

def save_session():
    timestamp = datetime.now(timezone.utc).isoformat()
    parent = None
    if session.exists() and session.stat().st_size:
        last = json.loads(session.read_text().splitlines()[-1])
        if last['type'] != 'session':
            parent = last['id']
    else:
        header = dict(type='session', version=3, id=str(uuid4()), timestamp=timestamp, cwd=os.getcwd())
        session.write_text(json.dumps(header) + '\n')
    with session.open('a') as f:
        for message in messages:
            key = uuid4().hex[:8]
            print(json.dumps(dict(type='message', id=key, parentId=parent, timestamp=timestamp, message=message)), file=f)
            parent = key

def answer(text='已收到'):
    message = dict(role='assistant', model='model', provider='innograd', stopReason='stop',
                   api='openai-completions', timestamp=int(time.time()*1000),
                   content=[dict(type='text', text=text)])
    messages.append(message)
    save_session()
    send(type='message_end', message=message)
    send(type='agent_end', messages=messages)
    send(type='agent_settled', aborted=False)

for line in sys.stdin:
    body = json.loads(line)
    cmd = body["type"]
    if cmd == "get_state":
        reply(model=dict(provider='innograd', id='model'))
        continue
    event = dict(pid=os.getpid(), command=cmd)
    if cmd == 'prompt':
        path = Path(os.environ['TEACHER_AGENT_GRANT_DIR']) / os.environ['TEACHER_AGENT_GRANT_FILE']
        event['resumed'] = session.exists() and session.stat().st_size > 0
        event['grant'] = hashlib.sha256(path.read_bytes()).hexdigest()
        path.unlink()
    with open(log, 'a') as f:
        print(json.dumps(event), file=f)
    if cmd == 'abort':
        reply()
        send(type='agent_settled', aborted=True)
        break
    messages.append(dict(role='user', content=[dict(type='text', text=body['message'])],
                         timestamp=int(time.time()*1000)))
    if cmd == 'steer':
        assert body['message'] == '补充要求'
        reply(disposition='queued')
        answer()
    elif cmd == 'prompt':
        reply(disposition='started')
        send(type='agent_start')
        question = json.loads(body['message'].splitlines()[-1])['user_message']
        if question == '流式回答':
            first = '已收到'
            tail = '你的问题<a2ui>\nroot = Heading("回复确认")\n</a2ui>'
            send(type='message_update', assistantMessageEvent=dict(type='thinking_delta', delta='PRIVATE_TRACE'))
            time.sleep(0.4)
            send(type='message_update', assistantMessageEvent=dict(type='text_delta', delta=first))
            time.sleep(0.65)
            send(type='message_update', assistantMessageEvent=dict(type='text_delta', delta=tail))
            time.sleep(0.4)
            answer(first + tail)
        elif question != '等待控制':
            answer()
''')
    executable.chmod(0o700)
    for name, value in dict(PI_BIN=str(executable), AI_MODE="pi", AI_BASE_URL="https://gateway.invalid",
                            AI_MODEL="model", AI_API_KEY="synthetic", TEACHER_AGENT_MCP_URL="http://localhost/mcp",
                            TEACHER_AGENT_TIMEOUT_SECONDS="4").items():
        monkeypatch.setenv(name, value)
    planner = build_planner()
    app.state.teacher_query_engine.planner = planner
    yield clients, log


def ask(client: Client, url: str, key: str, message: str) -> Response:
    return post(client, url, {"input": {"mode": "natural_language", "message": message}}, key)


def test_stream_shows_only_public_answer_before_commit_and_resumes_at_same_event(rpc: Rpc) -> None:
    clients, log = rpc
    teacher = clients["teacher"]
    url = f"{ROOT}/{post(teacher, ROOT, {}).json()['id']}/turns"
    endpoint = f"{url}/live/runtime"
    with ThreadPoolExecutor() as pool:
        job = pool.submit(ask, teacher, url, "live", "流式回答")
        deadline = monotonic() + 2
        while not log.exists() and monotonic() < deadline:
            sleep(0.02)
        state = teacher.get(endpoint).json()
        while state.get("preview", {}).get("phase") != "reasoning" and monotonic() < deadline:
            sleep(0.025)
            state = teacher.get(endpoint).json()
        assert state["preview"] == {"phase": "reasoning", "text": ""}
        assert "PRIVATE_TRACE" not in str(state)
        while not state.get("preview", {}).get("surface") and not job.done() and monotonic() < deadline:
            sleep(0.025)
            state = teacher.get(endpoint).json()
        preview = state["preview"]
        assert preview["phase"] == "writing" and preview["text"] == ""
        draft, = preview["surface"]["messages"]
        assert draft["createSurface"]["components"] == [{"id": "root", "component": "Text", "text": "已收到"}]
        assert not job.done()
        assert clients["manager"].get(endpoint + "/events").status_code == 404
        response = teacher.get(endpoint + "/events", headers={"Last-Event-ID": str(state["seq"])})
        submitted = job.result(timeout=3)
        assert submitted.status_code == 200, submitted.text
        prose, heading = submitted.json()["turn"]["messages"]
        assert prose["createSurface"]["components"] == [{"id": "root", "component": "Text", "text": "已收到你的问题"}]
        assert heading["createSurface"]["components"] == [{"id": "root", "component": "Heading", "text": "回复确认"}]
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert frames[0]["seq"] == state["seq"] and frames[0]["preview"] == preview
    assert frames[1]["seq"] == state["seq"]
    assert frames[1]["preview"]["delta"] == {"start": 1, "appendText": "你的问题", "messages": [heading]}
    assert frames[-1]["status"] == "finished" and "preview" not in frames[-1]
    assert all(secret not in response.text for secret in ("PRIVATE_TRACE", "blocks", "<a2ui>"))
    assert '"preview"' not in teacher.get(endpoint + "/events").text


def test_native_sse_diffs_only_within_one_connection(
    rpc: tuple[dict[str, Client], Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    teacher = rpc[0]["teacher"]
    endpoint = f"{ROOT}/chat/turns/live/runtime/events"

    def prose(text: str) -> dict[str, object]:
        return {"version": "1.0", "createSurface": {
            "surfaceId": "part-1", "components": [{"id": "root", "component": "Text", "text": text}],
        }}

    def snapshot(*messages: dict[str, object], item: str = "bound data") -> dict[str, object]:
        return {"seq": 3, "status": "running", "preview": {
            "phase": "writing", "text": "",
            "surface": {"messages": list(messages), "bindings": [{"items": [item]}]},
        }}

    first = snapshot(prose("draft"))
    extended = snapshot(prose("draft continued"))
    chart: dict[str, object] = {"version": "1.0", "createSurface": {"surfaceId": "part-2"}}
    complete = snapshot(prose("draft continued"), chart)
    revision = snapshot(prose("replacement"))
    rebound = snapshot(prose("replacement"), item="updated")
    final = {"seq": 4, "status": "finished"}
    events = Mock(side_effect=[
        ([first], "running"),
        ([first], "running"),
        ([extended], "running"),
        ([complete], "running"),
        ([revision], "running"),
        ([rebound], "running"),
        ([final], "finished"),
        ([complete, final], "finished"),
    ])
    monkeypatch.setattr("app.teacher_agent.api._events", events)
    response = teacher.get(endpoint)
    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    assert response.text.count("bound data") == response.text.count("draft") == 1
    assert len(frames) == 6 and frames[0] == first and frames[-2:] == [rebound, final]
    assert frames[1]["preview"]["delta"] == {"start": 1, "appendText": " continued", "messages": []}
    assert frames[2]["preview"]["delta"] == {"start": 1, "messages": [chart]}
    assert frames[3]["preview"]["delta"] == {"start": 0, "messages": [prose("replacement")]}
    resumed = teacher.get(endpoint, headers={"Last-Event-ID": "3"})
    assert [json.loads(line[6:]) for line in resumed.text.splitlines() if line.startswith("data: ")] == [complete, final]


@pytest.mark.parametrize("action", ["steer", "stop"])
def test_rpc_controls_are_bound_to_teacher_conversation_and_turn(rpc: Rpc, action: str) -> None:
    clients, log = rpc
    teacher = clients["teacher"]
    url = f"{ROOT}/{post(teacher, ROOT, {}).json()['id']}/turns"
    endpoint = f"{url}/turn/runtime"
    with ThreadPoolExecutor() as pool:
        job = pool.submit(ask, teacher, url, "turn", "等待控制")
        deadline = monotonic() + 3
        while not log.exists() and monotonic() < deadline:
            sleep(0.02)
        assert log.exists(), job.result(timeout=4).text
        assert teacher.get(endpoint).json()["status"] == "running"
        assert clients["manager"].post(endpoint, json={"action": "stop"}).status_code == 409
        assert teacher.post(f"{url}/other/runtime", json={"action": "stop"}).status_code == 409
        assert teacher.post(endpoint, json={"action": "bash"}).status_code == 422
        assert teacher.post(endpoint, json={"action": "steer", "message": " "}).status_code == 422
        body = {"action": "stop"} if action == "stop" else {"action": "steer", "message": "补充要求"}
        assert teacher.post(endpoint, json=body).status_code == 200
        response = job.result(timeout=4)
    assert teacher.post(endpoint, json=body).status_code == 409
    expected = "cancelled" if action == "stop" else "finished"
    assert teacher.get(endpoint).json()["status"] == expected
    assert clients["manager"].get(endpoint + "/events").status_code == 404
    events_response = teacher.get(endpoint + "/events?after=1", headers={"Last-Event-ID": "2"})
    assert events_response.headers["content-type"].startswith("text/event-stream")
    frames = [json.loads(line[6:]) for line in events_response.text.splitlines() if line.startswith("data: ")]
    assert frames[-1]["status"] == expected
    assert [f["seq"] for f in frames] == list(range(3, frames[-1]["seq"] + 1))
    assert all(message not in str(frames) for message in ("等待控制", "补充要求"))
    assert teacher.get(ROOT.removesuffix("/conversations") + "/harness").json()["runs"][0]["status"] == expected
    events = [json.loads(line) for line in log.read_text().splitlines()]
    if action == "stop":
        assert response.status_code == 409 and response.json()["code"] == "TURN_CANCELLED"
        with pytest.raises(ProcessLookupError):
            os.kill(events[-1]["pid"], 0)
        assert not teacher.get(url.removesuffix("/turns")).json()["turns"]
    else:
        assert response.status_code == 200, response.text
        turn = response.json()["turn"]
        assert "补充要求" in turn["user_message"]
        prose, = turn["messages"]
        assert prose["createSurface"]["components"] == [{"id": "root", "component": "Text", "text": "已收到"}]
        assert [e["command"] for e in events] == ["prompt", "steer"]
        replay = ask(teacher, url, "turn", "等待控制").json()["turn"]
        assert replay["id"] == turn["id"] and replay["messages"] == turn["messages"]
        assert ask(teacher, url, "second", "继续").status_code == 200
        other = f"{ROOT}/{post(teacher, ROOT, {}).json()['id']}/turns"
        assert ask(teacher, other, "other", "你好").status_code == 200
        first, second, third = [e for e in map(json.loads, log.read_text().splitlines()) if e['command'] == 'prompt']
        assert [event["resumed"] for event in (first, second, third)] == [False, True, False]
        assert first["pid"] == second["pid"]
        assert second["pid"] != third["pid"]
        assert len({event["grant"] for event in (first, second, third)}) == 3


def test_control_after_scope_change_cannot_read_or_append(rpc: Rpc, env: WorkflowEnv) -> None:
    app, clients, _ = env
    teacher = clients["teacher"]
    conversation = post(teacher, ROOT, {}).json()["id"]
    path = f"{ROOT}/{conversation}/turns/live/runtime"
    engine = app.state.teacher_query_engine
    from app.teacher_agent.query_runs import query_scope
    from app.db import User
    with app.state.sessions() as session:
        user = session.get(User, env[2]["teacher"])
        key = (user.id, conversation, "live")
        digest = query_scope(session, user)[1]
    with engine.active_turns.register(key, digest, "旧问题", "pi") as control:
        control.start()
        engine.active_turns.heartbeat()
        control.update("steer", "原追加内容")
        control.stream_text("未提交的正文")
        prose, = teacher.get(path).json()["preview"]["surface"]["messages"]
        assert prose["createSurface"]["components"] == [{"id": "root", "component": "Text", "text": "未提交的正文"}]
        with app.state.sessions.begin() as session:
            for row in session.scalars(select(Supervision)):
                session.delete(row)
        for url in (path, path + "/events?after=2"):
            response = teacher.get(url)
            assert response.status_code == 404
            assert "未提交的正文" not in str(response.json())
        for body in ({"action": "stop"}, {"action": "steer", "message": "新指令"}):
            response = teacher.post(path, json=body)
            assert response.status_code == 404
            assert "原追加内容" not in str(response.json())
        assert control.steering == ["原追加内容"] and not control.cancelled.is_set()
