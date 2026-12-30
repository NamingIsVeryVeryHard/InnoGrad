"""H8 4+2 benchmark measurements and offline JSONL replay."""

from __future__ import annotations

import argparse
import json
import math
import os
import threading
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NotRequired

from pydantic import TypeAdapter
from typing_extensions import TypedDict

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

BASE_LOAD = Path(__file__).resolve().parents[2] / ".audit" / "h77-base-load.jsonl"
LIVE_PI_MS = 26350


class Turn(TypedDict):
    id: str
    status: str
    run_ids: list[str]
    answer_error: str | None
    messages: list[object]


class Sample(TypedDict):
    processes: int
    rssMiB: float
    phase: NotRequired[str]


class EventRow(TypedDict):
    lane: int
    kind: str
    n: int
    error: NotRequired[str]
    ms: NotRequired[float]
    receipts: NotRequired[list[tuple[str, str]]]


class Summary(TypedDict):
    engine: NotRequired[str]
    counts: NotRequired[list[int]]
    query_runs: int
    receipt_mismatch: NotRequired[bool]
    seconds: float
    target_seconds: NotRequired[int]
    batches: NotRequired[int | None]
    mode: NotRequired[str]
    model_calls: NotRequired[int]


EVENT = TypeAdapter(EventRow | Sample)
SUMMARY = TypeAdapter(Summary)


class Verdict(TypedDict):
    passed: bool
    failures: list[str]
    attempts: int
    errors: int
    error_rate: float | None
    turn_errors: int
    review_errors: int
    turn_p95_ms: float | None
    review_p95_ms: float | None
    h0_turn_p95_ms: float | None
    increase_pct: float | None
    expected_receipts: int
    resources: dict[str, dict[str, float]]


def p95(values: list[float]) -> float | None:
    if values:
        rank = math.ceil(0.95 * len(values))
        return sorted(values)[rank - 1]


def resources() -> dict[str, float]:
    parents: dict[int, int] = {}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            parents[int(proc.name)] = int(
                (proc / "stat").read_text().rsplit(")", 1)[1].split()[1]
            )
        except (OSError, ValueError, IndexError):
            continue
    family = {os.getpid()}
    while (
        children := {pid for pid, parent in parents.items() if parent in family}
        - family
    ):
        family.update(children)
    pages = 0
    for pid in family:
        try:
            pages += int(Path(f"/proc/{pid}/statm").read_text().split()[1])
        except (OSError, ValueError, IndexError):
            continue
    return {
        "processes": len(family),
        "rssMiB": round(pages * os.sysconf("SC_PAGE_SIZE") / 2**20, 1),
    }


def trend(
    samples: list[Sample], key: Literal["processes", "rssMiB"]
) -> dict[str, float]:
    settled = [s for s in samples if s.get("phase") == "settled"] or samples
    first, last = settled[0][key], settled[-1][key]
    return {
        "first": first,
        "last": last,
        "peak": max(s[key] for s in samples),
        "delta": round(last - first, 1),
    }


class ReceiptMismatch(ValueError):
    pass


def turn_receipts(turn: Turn, *, single: bool = False) -> list[tuple[str, str]]:
    ids = turn.get("run_ids")
    if not ids or (single and len(ids) != 1) or len(set(ids)) != len(ids):
        raise ReceiptMismatch("missing, duplicate or unexpected run_ids")
    if (
        turn.get("answer_error")
        or not turn.get("messages")
        or turn["status"] != "succeeded"
    ):
        raise ValueError("unsuccessful turn")
    return [(turn["id"], run_id) for run_id in ids]


class Run:
    def __init__(self) -> None:
        self.counts = [0] * 6
        self.errors: Counter[str] = Counter()
        self.ms: dict[str, list[float]] = {"turn": [], "review": []}
        self.receipts: Counter[tuple[str, str]] = Counter()
        self.legacy_turns = 0
        self.samples: list[Sample] = []
        self.mismatch = False
        self.lock = threading.Lock()

    def record(self, row: EventRow | Sample) -> None:
        if "rssMiB" in row:
            self.samples.append(row)
            return
        lane = row["lane"]
        kind = "turn" if lane < 4 else "review"
        if not 0 <= lane < 6 or row["kind"] != kind or row["n"] != self.counts[lane]:
            raise ValueError(f"missing, duplicate or invalid event in lane {lane}")
        self.counts[lane] += 1
        if "error" in row:
            self.errors[kind] += 1
            self.mismatch |= row["error"] == "ReceiptMismatch"
            return
        if "ms" not in row or not math.isfinite(row["ms"]) or row["ms"] < 0:
            raise ValueError("invalid latency")
        self.ms[kind].append(row["ms"])
        if kind == "turn":
            if "receipts" in row:
                self.mismatch |= not row["receipts"]
                self.receipts.update(row["receipts"])
            else:
                # Original simulated JSONL has one receipt per successful turn.
                self.legacy_turns += 1

    def emit(self, **row: object) -> None:
        with self.lock:
            self.record(EVENT.validate_python(row))
            print(json.dumps(row, ensure_ascii=False), flush=True)

    def sample(self, start: float, phase: str = "load") -> None:
        self.emit(t=round(time.monotonic() - start, 1), phase=phase, **resources())

    def check_receipts(self, sessions: sessionmaker[Session]) -> int:
        from sqlalchemy import select

        from app.db import QueryRun

        with sessions() as session:
            actual = Counter(session.execute(select(QueryRun.turn_id, QueryRun.id)))
        self.mismatch |= self.receipts != actual
        return actual.total()

    def result(
        self,
        summary: Summary,
        *,
        seconds: int,
        batches: int | None = None,
        h0_ms: float | None = None,
    ) -> Verdict:
        failed: list[str] = []
        total = sum(self.counts)
        errors = self.errors.total()
        expected = self.receipts.total() + self.legacy_turns
        if (
            not all(self.counts)
            or not self.ms["turn"]
            or not self.ms["review"]
            or not math.isfinite(summary["seconds"])
            or summary["seconds"] < seconds
            or (batches is not None and self.counts != [batches] * 6)
            or self.counts != summary.get("counts", self.counts)
        ):
            failed.append("incomplete run")
        if (
            self.mismatch
            or summary.get("receipt_mismatch")
            or (self.legacy_turns and "counts" in summary)
            or summary["query_runs"] != expected
        ):
            failed.append("receipt mismatch")
        if errors * 100 >= total:
            failed.append("error rate >= 1%")
        turn_ms = p95(self.ms["turn"])
        if (
            h0_ms is not None
            and turn_ms is not None
            and Decimal(str(turn_ms)) * 5 > Decimal(str(h0_ms)) * 6
        ):
            failed.append("turn P95 increase > 20%")
        if not self.samples:
            failed.append("missing resource samples")
        return {
            "passed": not failed,
            "failures": failed,
            "attempts": total,
            "errors": errors,
            "error_rate": errors / total if total else None,
            "turn_errors": self.errors["turn"],
            "review_errors": self.errors["review"],
            "turn_p95_ms": turn_ms,
            "review_p95_ms": p95(self.ms["review"]),
            "h0_turn_p95_ms": h0_ms,
            "increase_pct": round((turn_ms / h0_ms - 1) * 100, 3)
            if h0_ms and turn_ms is not None
            else None,
            "expected_receipts": expected,
            "resources": {
                key: trend(self.samples, key) for key in ("processes", "rssMiB")
            }
            if self.samples
            else {},
        }

    def finish(
        self,
        *,
        engine: str,
        start: float,
        seconds: int,
        h0_ms: float | None,
        query_runs: int,
        batches: int | None = None,
        mode: str | None = None,
        model_calls: int | None = None,
    ) -> None:
        summary = Summary(
            engine=engine,
            counts=self.counts,
            query_runs=query_runs,
            receipt_mismatch=self.mismatch,
            seconds=time.monotonic() - start,
            target_seconds=seconds,
            batches=batches,
        )
        if mode is not None:
            summary["mode"] = mode
        if model_calls is not None:
            summary["model_calls"] = model_calls
        verdict = self.result(summary, seconds=seconds, batches=batches, h0_ms=h0_ms)
        print(json.dumps({**summary, "gate": verdict}), flush=True)
        if not verdict["passed"]:
            raise SystemExit(1)


def read_log(path: Path) -> tuple[Run, Summary]:
    run = Run()
    summary: Summary | None = None
    with path.open() as stream:
        for line in stream:
            if summary is not None:
                raise ValueError(f"{path}: data after summary")
            row: dict[str, object] = json.loads(line)
            if "query_runs" in row:
                summary = SUMMARY.validate_python(row)
            else:
                run.record(EVENT.validate_python(row))
    if summary is None:
        raise ValueError(f"{path}: incomplete run, missing summary")
    return run, summary


def load_h0(path: Path, engine: str, seconds: int) -> float:
    run, summary = read_log(path)
    if (
        summary.get("engine", "pi") != engine
        or summary.get("batches") is not None
        or summary.get("mode", "base") != "base"
    ):
        raise ValueError("H0 engine or workload mismatch")
    if summary.get("target_seconds", int(summary["seconds"])) != seconds:
        raise ValueError("H0 duration mismatch")
    result = run.result(summary, seconds=seconds)
    if not result["passed"] or not result["turn_p95_ms"]:
        raise ValueError(f"invalid H0: {result}")
    return result["turn_p95_ms"]


def live_h0(engine: str, h0_ms: float | None) -> float:
    if h0_ms is None and engine == "pi":
        return LIVE_PI_MS
    if not h0_ms or not math.isfinite(h0_ms) or h0_ms <= 0:
        raise ValueError(f"supply --h0-ms for live {engine}")
    return h0_ms


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument(
        "--seconds", type=int, help="Expected duration for a legacy simulated log"
    )
    parser.add_argument("--baseline", type=Path, default=BASE_LOAD)
    parser.add_argument("--h0-ms", type=float, help="Live turn P95 in milliseconds")
    args = parser.parse_args()
    try:
        run, summary = read_log(args.log)
        engine = summary.get("engine", "pi")
        batches = summary.get("batches")
        seconds = summary.get("target_seconds", args.seconds)
        if seconds is None or (args.seconds is not None and seconds != args.seconds):
            raise ValueError("missing or inconsistent --seconds")
        if batches is None:
            h0_ms = load_h0(args.baseline, engine, seconds)
        else:
            h0_ms = live_h0(engine, args.h0_ms)
        result = run.result(summary, seconds=seconds, batches=batches, h0_ms=h0_ms)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)
