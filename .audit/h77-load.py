"""Run four turn lanes and two review lanes with a simulated model."""

import argparse
import concurrent.futures
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from itertools import count
from pathlib import Path
from threading import Barrier, Event

import httpx
from app.db import connect
from app.model_client.requests import job_config, request_submission_review
from app.seed import seed
from dotenv import dotenv_values
from h77_gate import BASE_LOAD, Run, load_h0, turn_receipts

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("engine", choices=("pi", "dsh"))
parser.add_argument("mode", help="base collects H0, current uses the runner")
parser.add_argument("seconds", type=int)
parser.add_argument("--baseline", type=Path, default=BASE_LOAD)
args = parser.parse_args()
baseline = args.mode == "base"
seconds = args.seconds
if seconds <= 0:
    parser.error("expected positive seconds")
try:
    h0_ms = None if baseline else load_h0(args.baseline, args.engine, seconds)
except (ValueError, KeyError, TypeError, OSError) as exc:
    parser.error(str(exc))

with ExitStack() as stack:
    root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
    from test_harness_engines import (
        REVIEW,
        Gateway,
        Thread,
        ThreadingHTTPServer,
        finish_answer,
    )

    finish_answer.set()
    gateway = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)

    class Calls:
        count = 0

        def append(self, body):
            self.count += 1

        def __len__(self):
            return self.count

    gateway.calls = Calls()
    Gateway.log_message = lambda *args: None
    os.environ["REVIEW_WORKFLOW"] = "agent"
    Thread(target=gateway.serve_forever, daemon=True).start()
    stack.callback(gateway.server_close)
    stack.callback(gateway.shutdown)
    executable = os.environ.get("PI_BIN") or dotenv_values(".env")["PI_BIN"]
    sock = stack.enter_context(socket.socket())
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    os.environ.update(
        DATABASE_URL="sqlite:///" + str(root / "db"),
        FILE_ROOT=str(root / "files"),
        PYTHON_DOTENV_DISABLED="1",
        HARNESS_RUNNER="0" if baseline else "1",
        AI_MODE=args.engine,
        PI_BIN=str(executable),
        AI_MODEL="simulated",
        AI_BASE_URL="http://127.0.0.1:" + str(gateway.server_port) + "/v1",
        AI_API="openai-completions",
        AI_API_KEY="synthetic",
        TEACHER_AGENT_MCP_URL=url
        + ("/api/v1/teacher-agent/mcp" if baseline else "/mcp"),
        AI_ALLOW_INTERNAL_HTTP="1",
        TEACHER_AGENT_TIMEOUT_SECONDS="45",
    )
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    db, sessions = connect()
    users = seed(sessions)

    def stop(p):
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=25)

    def launch(*args):
        p = subprocess.Popen(
            [sys.executable, "-m", *args],
            pass_fds=(sock.fileno(),) if args[0] == "uvicorn" else (),
        )
        stack.callback(stop, p)
        return p

    sock.listen()
    api = launch(
        "uvicorn",
        "app.main:app",
        "--workers",
        "1" if baseline else "2",
        "--fd",
        str(sock.fileno()),
        "--log-level",
        "warning",
        "--no-access-log",
    )
    if not baseline:
        runner = launch("app.harness.runner")
    client = stack.enter_context(
        httpx.Client(base_url=url, trust_env=False, timeout=100)
    )
    login = (
        client.post(
            "/api/v1/auth/login",
            json={"username": "teacher", "password": users["teacher"]},
        )
        .raise_for_status()
        .json()
    )
    client.headers["X-CSRF-Token"] = login["csrf_token"]
    path = "/api/v1/teacher-agent/conversations"

    def post(path, key, body):
        r = client.post(path, headers={"Idempotency-Key": key}, json=body)
        return r.raise_for_status().json()

    end = Event()
    run = Run()

    def sample():
        while not end.wait(10):
            run.sample(start)

    gate = Barrier(6)

    def lane(i):
        gate.wait(timeout=30)
        cid = None
        phase = "review" if i >= 4 else "turn"
        for n in count():
            if time.monotonic() - start >= seconds:
                break
            try:
                if i >= 4:
                    tick = time.monotonic()
                    payload = {"title": f"REVIEW_SYNTHETIC {i} {n}", "files": []}
                    result = request_submission_review(
                        job_config(), "Only answer in JSON.", payload
                    )
                    if result != REVIEW:
                        raise ValueError("unexpected review")
                    row = {"ms": round((time.monotonic() - tick) * 1000, 1)}
                else:
                    if n % 10 == 0 or not cid:
                        cid = post(path, f"create-{i}-{n}", {})["id"]
                    tick = time.monotonic()
                    turn = post(
                        path + "/" + cid + "/turns",
                        f"turn-{i}-{n}",
                        {
                            "input": {
                                "mode": "natural_language",
                                "message": f"查询博士论文数量 {i} {n}",
                            }
                        },
                    )["turn"]
                    elapsed = round((time.monotonic() - tick) * 1000, 1)
                    row = {"ms": elapsed, "receipts": turn_receipts(turn, single=True)}
            except Exception as exc:  # noqa: BLE001 - count each worker failure in the denominator
                run.emit(
                    lane=i,
                    kind=phase,
                    n=n,
                    error=type(exc).__name__,
                    detail=str(exc)[:150],
                )
                cid = None
                time.sleep(1)
            else:
                run.emit(lane=i, kind=phase, n=n, **row)

    start = time.monotonic()
    monitor = Thread(target=sample, daemon=True)
    monitor.start()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        tasks = [pool.submit(lane, i) for i in range(6)]
        for task in tasks:
            task.result()
    end.set()
    monitor.join()
    if not run.samples:
        run.sample(start)
    run.finish(
        engine=args.engine,
        start=start,
        seconds=seconds,
        h0_ms=h0_ms,
        query_runs=run.check_receipts(sessions),
        model_calls=len(gateway.calls),
        mode=args.mode,
    )
