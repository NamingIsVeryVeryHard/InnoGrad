"""Loopback HTTP benchmark. Requires a migrated, empty test database."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Generator
from contextlib import AsyncExitStack, contextmanager
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import httpx
from pydantic import TypeAdapter
from sqlalchemy import func, select

from app.db import QueryRun, User, connect
from app.intake.students import StudentRecord
from app.seed import seed

OBJECT = TypeAdapter(dict[str, object])
LEGACY = "/api/v1/teacher-agent/mcp"
REMOTE = "/mcp"


@contextmanager
def serve(workers: int) -> Generator[str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(512)
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--fd",
                str(listener.fileno()),
                "--workers",
                str(workers),
                "--log-level",
                "error",
                "--no-access-log",
            ],
            pass_fds=(listener.fileno(),),
            env={**os.environ, "MCP_ONLY": "1" if workers > 1 else "0"},
        )
        try:
            with httpx.Client(base_url=url, timeout=0.5, trust_env=False) as probe:
                for _ in range(40):
                    try:
                        if probe.post(REMOTE).status_code == 401:
                            break
                    except httpx.TransportError:
                        if process.poll() is not None:
                            raise RuntimeError("API failed to start") from None
                else:
                    raise TimeoutError("API startup timed out")
            yield url
        finally:
            process.terminate()
            process.wait(timeout=30)


def credentials(url: str, password: str) -> dict[str, str]:
    with httpx.Client(base_url=url, trust_env=False) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "manager", "password": password}
        )
        csrf = OBJECT.validate_json(login.raise_for_status().content)["csrf_token"]
        issued = client.post(
            "/api/v1/mcp/tokens",
            headers={"X-CSRF-Token": str(csrf)},
            json={"client_id": "benchmark", "scopes": ["read", "write"]},
        )
        token = OBJECT.validate_json(issued.raise_for_status().content)["access_token"]
        return {LEGACY: str(client.cookies["session"]), REMOTE: str(token)}


async def measure(
    clients: list[httpx.AsyncClient],
    path: str,
    token: str,
    count: int,
    *,
    write: bool = False,
) -> int:
    concurrency = len(clients)
    latencies: list[float] = []
    errors: Counter[str] = Counter()
    ids: set[str] = set()
    args = (
        {
            "student_number": "T-0090",
            "name": "压力测试",
            "idempotency_key": "single-admission",
        }
        if write
        else {}
    )
    params = {
        "name": "create_student_record" if write else "list_students",
        "arguments": args,
    }

    async def invoke(client: httpx.AsyncClient, offset: int) -> None:
        for number in range(offset, count, concurrency):
            start = time.perf_counter()
            try:
                response = await client.post(
                    path,
                    headers={"Authorization": "Bearer " + token},
                    json={
                        "jsonrpc": "2.0",
                        "id": number,
                        "method": "tools/call",
                        "params": params,
                    },
                )
                if response.status_code != 200:
                    errors[str(response.status_code)] += 1
                    continue
                packet = OBJECT.validate_json(response.content)
                result = OBJECT.validate_python(packet.get("result"))
                if packet.get("id") != number or result.get("isError"):
                    errors["tool_error"] += 1
                    continue
                if write:
                    ids.add(
                        str(
                            OBJECT.validate_python(result["structuredContent"])[
                                "student_id"
                            ]
                        )
                    )
                elif not all(
                    value in response.text for value in ("student1", "student2")
                ):
                    errors["incorrect"] += 1
                    continue
                latencies.append((time.perf_counter() - start) * 1000)
            except httpx.HTTPError:
                errors["transport"] += 1

    started = time.perf_counter()
    await asyncio.gather(*(invoke(client, i) for i, client in enumerate(clients)))
    elapsed = time.perf_counter() - started
    success = len(latencies)
    if not success or (write and len(ids) != 1):
        raise AssertionError(f"failed run: {errors}, {len(ids)} IDs")
    print(
        json.dumps(
            {
                "path": path,
                "warmup": count == 32,
                "write": write,
                "concurrency": concurrency,
                "ok": success,
                "errors": dict(errors),
                "rps": round(success / elapsed, 1),
                "p50_ms": round(median(latencies), 1),
                "p95_ms": round(sorted(latencies)[(success * 95 - 1) // 100], 1),
            }
        ),
        flush=True,
    )
    return success


async def benchmark(url: str, password: str, workers: int) -> int:
    tokens = credentials(url, password)
    runs = 0
    concurrency = 8 if workers == 1 else 32
    endpoints = [LEGACY, REMOTE] if workers == 1 else [REMOTE]
    async with AsyncExitStack() as stack:
        clients = [
            await stack.enter_async_context(
                httpx.AsyncClient(base_url=url, trust_env=False, timeout=30)
            )
            for _ in range(concurrency)
        ]
        for path in endpoints:
            warm = await measure(clients, path, tokens[path], 32)
            runs += warm
        for _ in range(5):
            for path in endpoints:
                completed = await measure(clients, path, tokens[path], 160)
                runs += completed
        if workers > 1:
            await measure(clients, REMOTE, tokens[REMOTE], 128, write=True)
    return runs


def main() -> None:
    with TemporaryDirectory() as root:
        os.environ.update(
            DATABASE_URL=os.environ["MCP_BENCHMARK_DATABASE_URL"],
            FILE_ROOT=str(Path(root) / "files"),
            AI_MODE="rules",
            PYTHON_DOTENV_DISABLED="1",
        )
        engine, factory = connect()
        with factory() as session:
            if session.scalar(select(User.id).limit(1)) is not None:
                raise SystemExit("Expected an empty benchmark database")
        password = seed(factory)["manager"]
        runs = 0
        for workers in (1, 4):
            print(f"workers={workers}", flush=True)
            with serve(workers) as url:
                runs += asyncio.run(benchmark(url, password, workers))
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(QueryRun)) == runs
            assert session.scalar(select(func.count()).select_from(StudentRecord)) == 1
        print(f"verified {runs} query runs and one new student record")
        engine.dispose()


if __name__ == "__main__":
    main()
