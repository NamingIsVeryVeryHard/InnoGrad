"""H8 4+2 benchmark measurements and offline JSONL replay."""

import argparse
import json
import math
import os
import threading
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

BASE_LOAD = Path(__file__).with_name("h77-base-load.jsonl")
LIVE_PI_MS = 26350


def p95(values):
    if values:
        rank = math.ceil(0.95 * len(values))
        return sorted(values)[rank - 1]


def resources():
    parents = {}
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


def trend(samples, key):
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


def turn_receipts(turn, *, single=False):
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
    def __init__(self):
        self.counts = [0] * 6
        self.errors = Counter()
        self.ms = {"turn": [], "review": []}
        self.receipts = Counter()
        self.legacy_turns = 0
        self.samples = []
        self.mismatch = False
        self.lock = threading.Lock()

    def record(self, row):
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
        if not math.isfinite(row["ms"]) or row["ms"] < 0:
            raise ValueError("invalid latency")
        self.ms[kind].append(row["ms"])
        if kind == "turn":
            if "receipts" in row:
                self.mismatch |= not row["receipts"]
                self.receipts.update(tuple(pair) for pair in row["receipts"])
            else:
                # Original simulated JSONL has one receipt per successful turn.
                self.legacy_turns += 1

    def emit(self, **row):
        with self.lock:
            self.record(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)

    def sample(self, start, phase="load"):
        self.emit(t=round(time.monotonic() - start, 1), phase=phase, **resources())

    def check_receipts(self, sessions):
        from app.db import QueryRun
        from sqlalchemy import select

        with sessions() as session:
            actual = Counter(session.execute(select(QueryRun.turn_id, QueryRun.id)))
        self.mismatch |= self.receipts != actual
        return actual.total()

    def result(self, summary, *, seconds, batches=None, h0_ms=None):
        failed = []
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
        self, *, engine, start, seconds, h0_ms, query_runs, batches=None, **extra
    ):
        summary = dict(
            engine=engine,
            counts=self.counts,
            query_runs=query_runs,
            receipt_mismatch=self.mismatch,
            seconds=time.monotonic() - start,
            target_seconds=seconds,
            batches=batches,
            **extra,
        )
        summary["gate"] = self.result(
            summary, seconds=seconds, batches=batches, h0_ms=h0_ms
        )
        print(json.dumps(summary), flush=True)
        if not summary["gate"]["passed"]:
            raise SystemExit(1)


def read_log(path):
    run = Run()
    summary = None
    with path.open() as stream:
        for line in stream:
            if summary is not None:
                raise ValueError(f"{path}: data after summary")
            row = json.loads(line)
            if "query_runs" in row:
                summary = row
            else:
                run.record(row)
    if summary is None:
        raise ValueError(f"{path}: incomplete run, missing summary")
    return run, summary


def load_h0(path, engine, seconds):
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


def live_h0(engine, h0_ms):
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
