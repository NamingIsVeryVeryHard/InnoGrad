"""Compare authenticated reads on one SQLite fixture across two backend checkouts.

Run with a backend interpreter: python reads.py BASE_BACKEND [CANDIDATE_BACKEND].
Each checkout runs in a separate interpreter. The driver alternates timed requests.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ROLES = ("teacher", "student1", "manager", "operator")
QUEUE = "/api/v1/review-queue"
LIST = "/api/v1/submissions?limit=100"


def populate(app, visible, histories):
    from sqlalchemy import select
    from app.db import (
        AIJob,
        Archive,
        Base,
        Correction,
        Decision,
        File,
        ReviewChange,
        Submission,
        Supervision,
        User,
        Version,
    )
    from app.seed import seed

    Base.metadata.create_all(app.state.engine)
    accounts = seed(app.state.sessions)
    total = 600 if histories == 0 else 100
    with app.state.sessions.begin() as s:
        ids = {u.username: u.id for u in s.scalars(select(User))}
        rel = s.scalar(
            select(Supervision).where(
                Supervision.student_id == ids["student2"],
                Supervision.teacher_id == ids["teacher"],
            )
        )
        rel.valid_to = "2000-01-01"
        for i in range(total):
            owner = "student1" if i % (total // visible) == 0 else "student2"
            sid = f"s{i:04}"
            number = max(1, histories)
            vid = f"{sid}-v{number}"
            stamp = f"2026-11-01T10:{i // 60:02}:{i % 60:02}+00:00"
            s.add(
                Submission(
                    id=sid,
                    student_id=ids[owner],
                    kind="paper",
                    reviewer_id=ids["teacher"],
                    status="pending_review",
                    current_version_id=vid,
                    created_at=stamp,
                )
            )
            s.flush()
            for n in range(1, number + 1):
                form = {"contribution": "a" * 2000} if histories else {}
                s.add(
                    Version(
                        id=f"{sid}-v{n}",
                        submission_id=sid,
                        number=n,
                        snapshot={"form": form, "file_ids": [], "requirements": {}},
                    )
                )
            s.flush()
            for attempt in range(i % 3 if not histories else 0):
                s.add(
                    AIJob(
                        id=f"{sid}-j{attempt}",
                        submission_id=sid,
                        version_id=vid,
                        requested_by=ids[owner],
                        input_pack={},
                        input_hash="x",
                        config={"mode": "chat"},
                        status=("queued", "running")[attempt],
                        created_at=stamp,
                    )
                )
        if not histories:
            # Late V1 work on a submission now at V2, including tied V2 attempts.
            sub = s.get(Submission, "s0010")
            sub.current_version_id = "v2"
            s.add(
                Version(
                    id="v2",
                    submission_id=sub.id,
                    number=2,
                    snapshot={"form": {}, "file_ids": []},
                )
            )
            s.flush()
            for i in range(24):
                s.add(
                    AIJob(
                        id=f"retry{i:02}",
                        submission_id=sub.id,
                        version_id="v2",
                        requested_by=ids["teacher"],
                        input_pack={},
                        input_hash="y",
                        config={"mode": "chat"},
                        status=("cancelled", "failed")[i % 2],
                        created_at="2020-01-01",
                    )
                )
            s.add(
                Submission(
                    id="draft",
                    kind="paper",
                    student_id=ids["student1"],
                    reviewer_id=ids["teacher"],
                )
            )
        if histories == -1:
            # Preserve the order of complete REST arrays, including an older effective archive.
            sub = s.get(Submission, "s0000")
            sub.status = "pending_review"
            sub.current_version_id = "a-current"
            sub.draft = {"file_ids": ["private"], "file_roles": {"private": "draft"}}
            first = s.get(Version, "s0000-v1")
            first.snapshot = {
                "form": {"title": "prior"},
                "file_ids": ["z-file", "a-file"],
                "file_roles": {"z-file": "old"},
            }
            s.add(
                Version(
                    id="a-current",
                    number=2,
                    submission_id=sub.id,
                    snapshot={
                        "form": {"title": "current"},
                        "file_ids": ["z-file"],
                        "file_roles": {"z-file": "current"},
                    },
                )
            )
            for fid in ("z-file", "a-file", "private"):
                s.add(
                    File(
                        id=fid,
                        submission_id=sub.id,
                        owner_id=sub.student_id,
                        storage_key=fid,
                        name=fid,
                        media_type="text/plain",
                        sha256="a" * 64,
                        size=10,
                    )
                )
            s.flush()
            s.add(
                Decision(
                    id="old",
                    version_id=first.id,
                    reviewer_id=ids["teacher"],
                    outcome="approved",
                    opinion="v1",
                )
            )
            s.flush()
            s.add(Archive(id="active", version_id=first.id, decision_id="old"))
            s.flush()
            sub.effective_archive_id = "active"
            s.add(
                Correction(
                    submission_id=sub.id,
                    archive_id="active",
                    requested_by=sub.student_id,
                    reason="typo",
                    status="opened",
                )
            )
            s.add(
                ReviewChange(
                    submission_id=sub.id,
                    actor_id=ids["manager"],
                    reviewer_id=ids["teacher"],
                    reason="reassignment",
                )
            )
            s.add(
                AIJob(
                    id="attempt",
                    submission_id=sub.id,
                    version_id=sub.current_version_id,
                    requested_by=ids["teacher"],
                    input_pack={},
                    input_hash="y",
                    config={"mode": "rules"},
                    status="succeeded",
                )
            )
    return accounts


def serve(args):
    sys.path.insert(0, str(Path(args.serve).resolve()))
    from fastapi.testclient import TestClient
    from sqlalchemy import event
    from app.main import create_app

    app = create_app(f"sqlite:///{args.fixture}/data.db", f"{args.fixture}/files")
    passwords = Path(args.fixture, "accounts.json")
    if not passwords.exists():
        passwords.write_text(json.dumps(populate(app, args.visible, args.histories)))
    accounts = json.loads(passwords.read_text())
    with ExitStack() as stack:
        clients = {}
        for role in ROLES:
            client = clients[role] = stack.enter_context(TestClient(app))
            client.post(
                "/api/v1/auth/login",
                json={"username": role, "password": accounts[role]},
            ).raise_for_status()
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=args.concurrency))

        def timed_get(role, path):
            start = time.perf_counter_ns()
            response = clients[role].get(path)
            elapsed = (time.perf_counter_ns() - start) / 1e6
            response.raise_for_status()
            return elapsed, response

        print("ready", flush=True)
        for line in sys.stdin:
            role, path, full = json.loads(line)
            statements = []

            def count(*args):
                statements.append(1)

            if full:
                event.listen(app.state.engine, "before_cursor_execute", count)
            if full or args.concurrency == 1:
                elapsed, response = timed_get(role, path)
                elapsed = [elapsed]
            else:
                futures = [
                    pool.submit(timed_get, role, path) for _ in range(args.concurrency)
                ]
                results = [f.result() for f in futures]
                response = results[0][1]
                assert all(r.content == response.content for _, r in results)
                elapsed = [t for t, _ in results]
            if full:
                event.remove(app.state.engine, "before_cursor_execute", count)
            print(
                json.dumps(
                    [
                        elapsed,
                        len(statements),
                        len(response.content),
                        response.json() if full else None,
                    ]
                ),
                flush=True,
            )


def compare(args):
    scenarios = [(300, 0), (60, 0)]
    if args.concurrency == 1:
        scenarios.extend([(100, 1), (100, 5), (100, -1)])
    for visible, histories in scenarios:
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            processes = []
            for backend in args.backends:
                p = stack.enter_context(
                    subprocess.Popen(
                        [
                            sys.executable,
                            __file__,
                            "--concurrency",
                            str(args.concurrency),
                            "--serve",
                            str(Path(backend).resolve()),
                            "--fixture",
                            folder,
                            "--visible",
                            str(visible),
                            "--histories",
                            str(histories),
                        ],
                        cwd=folder,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        text=True,
                    )
                )
                processes.append(p)
                stack.callback(p.stdin.close)
                assert p.stdout.readline().strip() == "ready"

            def request(p, role, path, full):
                p.stdin.write(json.dumps([role, path, full]) + "\n")
                p.stdin.flush()
                return json.loads(p.stdout.readline())

            path = LIST if histories else QUEUE
            for role in ROLES:
                responses = [request(p, role, path, True) for p in processes]
                assert all(r[3] == responses[0][3] for r in responses), (role, path)
                if role == "teacher":
                    assert len(responses[0][3]) == visible
                    if not histories:
                        assert (
                            next(
                                row
                                for row in responses[0][3]
                                if row["submission_id"] == "s0010"
                            )["job_id"]
                            == "retry23"
                        )
                    stats = [(r[1], r[2]) for r in responses]
            cases = list(zip(processes, [path] * len(processes), args.backends))
            if histories > 0 and len(processes) > 1:
                summary = "/api/v1/workbench/summary"
                _, sql, size, body = request(processes[-1], "teacher", summary, True)
                assert body["status_counts"] == {"pending_review": visible}
                assert body["todos"]["pending"]["count"] == visible
                assert [item["id"] for item in body["todos"]["pending"]["items"]] == [
                    f"s{i:04}" for i in range(99, 95, -1)
                ]
                cases.append((processes[-1], summary, args.backends[-1]))
                stats.append((sql, size))
            timings = [[] for _ in cases]
            for i in range(args.samples):
                for j in (
                    range(len(cases)) if i % 2 == 0 else reversed(range(len(cases)))
                ):
                    timings[j].extend(
                        request(cases[j][0], "teacher", cases[j][1], False)[0]
                    )
            for (_, route, label), times, (sql, size) in zip(cases, timings, stats):
                print(
                    json.dumps(
                        dict(
                            backend=label,
                            path=route,
                            concurrency=args.concurrency,
                            visible=visible,
                            histories=histories,
                            sql=sql,
                            bytes=size,
                            n=len(times),
                            p50=round(statistics.median(times), 2),
                            p95=round(
                                sorted(times)[math.ceil(0.95 * len(times)) - 1], 2
                            ),
                            minimum=round(min(times), 2),
                            maximum=round(max(times), 2),
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backends", nargs="*")
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--samples", type=int, default=21)
    parser.add_argument("--serve")
    parser.add_argument("--fixture")
    parser.add_argument("--visible", type=int)
    parser.add_argument("--histories", type=int)
    args = parser.parse_args()
    if args.serve:
        serve(args)
    elif args.backends:
        compare(args)
    else:
        parser.error("provide at least one backend directory")
