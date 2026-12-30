"""Run live 4+2 batches through teacher turns and formal DOCX analysis."""

import argparse
import concurrent.futures
import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Protocol, cast

import httpx
from dotenv import dotenv_values
from pydantic import BaseModel

from app.db import connect
from app.model_client.requests import job_config
from app.seed import seed
from app.seed_scenarios import docx_bytes
from app.submissions import review as submission_review
from benchmarks.harness_gate import ReceiptMismatch, Run, Turn, live_h0, turn_receipts


class Reviewer(Protocol):
    def analyze(
        self, pack: dict[str, object], config: dict[str, object], root: Path
    ) -> object: ...


class Report(BaseModel):
    blocks: list[object]
    checks: list[submission_review.Check]
    limitations: list[str]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=("pi", "dsh"))
    parser.add_argument("batches", type=int, nargs="?", default=30)
    parser.add_argument(
        "interval", type=int, nargs="?", default=60, help="Seconds per batch"
    )
    parser.add_argument(
        "--h0-ms",
        type=float,
        help="Live turn P95 in milliseconds, default 26350 for Pi",
    )
    args = parser.parse_args()
    if args.batches < 1 or args.interval < 0:
        parser.error("expected positive batches and a nonnegative interval")
    try:
        h0_ms = live_h0(args.engine, args.h0_ms)
    except ValueError as exc:
        parser.error(str(exc))

    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        config = dotenv_values(".env")
        for name in (
            "AI_MODEL",
            "AI_BASE_URL",
            "AI_API",
            "AI_API_KEY",
            "PI_BIN",
            "DSH_BIN",
        ):
            if value := config.get(name):
                os.environ.setdefault(name, value)
        os.environ["REVIEW_WORKFLOW"] = "agent"
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        os.environ.update(
            DATABASE_URL="sqlite:///" + str(root / "db"),
            FILE_ROOT=str(root / "files"),
            PYTHON_DOTENV_DISABLED="1",
            HARNESS_RUNNER="1",
            AI_MODE=args.engine,
            TEACHER_AGENT_MCP_URL=url + "/mcp",
            TEACHER_AGENT_TIMEOUT_SECONDS="120",
        )
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
        db, sessions = connect()
        stack.callback(db.dispose)
        users = seed(sessions)

        def stop(p: subprocess.Popen[bytes]) -> None:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=25)

        def launch(*args: str) -> None:
            p = subprocess.Popen(
                [sys.executable, "-m", *args],
                pass_fds=(sock.fileno(),) if args[0] == "uvicorn" else (),
            )
            stack.callback(stop, p)

        sock.listen()
        launch(
            "uvicorn",
            "app.main:app",
            "--workers",
            "2",
            "--fd",
            str(sock.fileno()),
            "--log-level",
            "warning",
            "--no-access-log",
        )
        launch("app.harness.runner")

        path = "/api/v1/teacher-agent/conversations"
        run = Run()
        print(args.engine, os.environ["AI_MODEL"], file=sys.stderr, flush=True)

        def review(i: int) -> dict[str, object]:
            title = f"合成论文 {batch}-{i}"
            data = docx_bytes(
                title,
                {
                    "作者": "张同学",
                    "发表日期": "2023年6月13日",
                    "贡献": "张同学负责设计实验",
                },
            )
            name = f"paper-{batch}-{i}.docx"
            (root / name).write_bytes(data)
            meta = {
                "id": "paper",
                "name": name,
                "storage_key": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            }
            form = {
                "title": title,
                "publication_status": "published",
                "publication_date": "2023-06-13",
                "authors": ["张同学"],
                "contribution": "设计实验",
            }
            pack: dict[str, object] = {
                "version_id": name,
                "files": [meta],
                "snapshot": {"form": form, "requirements": {"kind": "paper"}},
            }

            gate.wait(timeout=60)
            start = time.monotonic()
            report = Report.model_validate(
                cast(Reviewer, submission_review).analyze(pack, job_config(), root)
            )
            elapsed = round((time.monotonic() - start) * 1000, 3)
            if not report.blocks:
                raise ValueError(report.limitations)
            result = report.checks
            evidence = sum(
                bool(item.source_id) for check in result for item in check.evidence
            )
            if not evidence:
                raise ValueError("no DOCX evidence with source_id")
            return {"ms": elapsed, "checks": len(result), "evidence": evidence}

        def interaction(i: int) -> dict[str, object]:
            who = "teacher" if i % 2 == 0 else "manager"
            with httpx.Client(base_url=url, trust_env=False, timeout=250) as c:
                login = (
                    c.post(
                        "/api/v1/auth/login",
                        json={"username": who, "password": users[who]},
                    )
                    .raise_for_status()
                    .json()
                )
                c.headers["X-CSRF-Token"] = login["csrf_token"]
                cid = (
                    c.post(
                        path,
                        headers={"Idempotency-Key": f"create-{batch}-{i}"},
                        json={},
                    )
                    .raise_for_status()
                    .json()["id"]
                )
                turns = path + "/" + cid + "/turns"
                q = "请调用 summarize_papers 查询2026年博士论文总数，并按回执回答。"

                def ask() -> Turn:
                    response = c.post(
                        turns,
                        headers={"Idempotency-Key": f"query-{batch}-{i}"},
                        json={"input": {"mode": "natural_language", "message": q}},
                    )
                    return response.raise_for_status().json()["turn"]

                gate.wait(timeout=60)
                start = time.monotonic()
                result = ask()
                elapsed = round((time.monotonic() - start) * 1000, 3)
                receipts = turn_receipts(result)
                replay = ask()
                if (
                    replay["id"] != result["id"]
                    or replay.get("run_ids") != result["run_ids"]
                ):
                    raise ReceiptMismatch(
                        "idempotent replay returned different turn or receipts"
                    )
                return {
                    "ms": elapsed,
                    "receipts": receipts,
                    "messages": len(result["messages"]),
                }

        started = time.monotonic()
        count = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for batch in range(args.batches):
                gate = threading.Barrier(6)
                tasks = [pool.submit(interaction, i) for i in range(4)] + [
                    pool.submit(review, i) for i in range(2)
                ]
                concurrent.futures.wait(tasks, timeout=3)
                run.sample(started)
                for lane, job in enumerate(tasks):
                    try:
                        row = job.result()
                    except Exception as exc:  # noqa: BLE001 - count each worker failure in the denominator
                        row = {"error": type(exc).__name__, "detail": str(exc)[:180]}
                    run.emit(
                        lane=lane, kind="turn" if lane < 4 else "review", n=batch, **row
                    )
                count = run.check_receipts(sessions)
                run.sample(started, phase="settled")
                time.sleep(
                    max(0, started + (batch + 1) * args.interval - time.monotonic())
                )

        run.finish(
            engine=args.engine,
            start=started,
            seconds=args.batches * args.interval,
            batches=args.batches,
            h0_ms=h0_ms,
            query_runs=count,
        )


if __name__ == "__main__":
    main()
