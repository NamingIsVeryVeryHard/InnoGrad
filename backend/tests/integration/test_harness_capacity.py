import asyncio
from collections import Counter
from threading import Event, Lock
from time import monotonic

import httpx
import pytest

from app.teacher_agent.turn_control import current_turn


ROOT = "/api/v1/teacher-agent"


class HeldPlanner:
    mode = "pi"

    def __init__(self):
        self.release = Event()
        self.lock = Lock()
        self.tokens = {}
        self.active = self.peak = self.calls = 0

    def analyze(self, request, issue_token):
        token = issue_token()
        with self.lock:
            self.tokens[request.user_message] = token
            self.calls += 1
            self.active += 1
            self.peak = max(self.active, self.peak)
        try:
            assert self.release.wait(15)
            current_turn.get().check()
            return '{"blocks":[{"type":"Text","text":"已收到"}]}'
        finally:
            with self.lock:
                self.active -= 1


@pytest.fixture
def capacity(app_env, monkeypatch):
    app, clients, _ = app_env
    monkeypatch.setenv("TEACHER_AGENT_MAX_CONCURRENCY", "4")
    monkeypatch.setenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", "5")
    planner = app.state.teacher_query_engine.planner = HeldPlanner()
    teacher = clients["teacher"]
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                               cookies=teacher.cookies, headers=teacher.headers)
    return client, planner


async def conversations(client, count):
    urls = {}
    for i in range(count):
        response = await client.post(f"{ROOT}/conversations", json={}, headers={"Idempotency-Key": f"create-{i}"})
        assert response.status_code == 201, response.text
        urls[f"提问{i}"] = f"{ROOT}/conversations/{response.json()['id']}/turns"
    return urls


async def ask(client, url, message):
    return await client.post(url, headers={"Idempotency-Key": "ask"},
                             json={"input": {"mode": "natural_language", "message": message}})


def test_hundred_turns_leave_mcp_and_stop_available(capacity):
    client, planner = capacity

    async def burst():
        async with client:
            urls = await conversations(client, 100)
            tasks = [asyncio.create_task(ask(client, url, message)) for message, url in urls.items()]
            try:
                async with asyncio.timeout(5):
                    while planner.active < 4 or sum(t.done() for t in tasks) < 92:
                        await asyncio.sleep(0.01)
                    message, token = next(iter(planner.tokens.items()))
                    start = monotonic()
                    callback = await client.post(f"{ROOT}/mcp", headers={"Authorization": f"Bearer {token}"}, json={
                        "jsonrpc": "2.0", "id": "probe", "method": "tools/call",
                        "params": {"name": "query_papers", "arguments": {"spec": {
                            "filters": [{"field": "degree", "value": "博士"}],
                        }}},
                    })
                    elapsed = monotonic() - start
                    assert callback.json()["result"]["structuredContent"]["run"] == "r1", callback.text
                    start = monotonic()
                    stop = await client.post(f"{urls[message]}/ask/runtime", json={"action": "stop"})
                    print(f"MCP {elapsed:.3f}s, stop {monotonic() - start:.3f}s")
                    assert stop.json()["status"] == "stopping", stop.text
                    assert planner.active == 4
            finally:
                planner.release.set()
                responses = await asyncio.gather(*tasks)
            assert planner.peak == 4 and planner.active == 0
            assert Counter(r.status_code for r in responses) == {503: 92, 200: 7, 409: 1}
            for response in responses:
                if response.status_code == 503:
                    assert int(response.headers["Retry-After"]) > 0
                    assert response.json()["code"] == "PLANNER_UNAVAILABLE"
                elif response.status_code == 409:
                    assert response.json()["code"] == "TURN_CANCELLED"
            retry = next(m for m, r in zip(urls, responses) if r.status_code == 503)
            assert (await ask(client, urls[retry], retry)).status_code == 200
            assert (await ask(client, urls[retry], retry)).status_code == 200
            assert planner.calls == 9

    asyncio.run(burst())


@pytest.mark.parametrize("timeout", [0, 1])
def test_disconnect_does_not_free_running_slot(capacity, monkeypatch, timeout):
    client, planner = capacity
    monkeypatch.setenv("TEACHER_AGENT_MAX_CONCURRENCY", "1")
    monkeypatch.setenv("TEACHER_AGENT_QUEUE_TIMEOUT_SECONDS", str(timeout))

    async def disconnect():
        async with client:
            first, second = (await conversations(client, 2)).values()
            task = asyncio.create_task(ask(client, first, "第一轮"))
            try:
                async with asyncio.timeout(3):
                    while not planner.active:
                        await asyncio.sleep(0.01)
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                    start = monotonic()
                    response = await ask(client, second, "第二轮")
                    assert monotonic() - start >= timeout
                    assert response.status_code == 503 and response.headers["Retry-After"] == "1"
                    assert planner.calls == planner.active == 1
            finally:
                planner.release.set()
            async with asyncio.timeout(3):
                while True:
                    retry = await ask(client, second, "第二轮")
                    if retry.status_code != 503:
                        break
                    await asyncio.sleep(0.01)
            assert retry.status_code == 200, retry.text
            assert planner.calls == 2 and planner.peak == 1 and planner.active == 0

    asyncio.run(disconnect())
