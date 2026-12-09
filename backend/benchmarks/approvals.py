"""Measure submit, rerun, decision and one outbox archive with fresh SQLite records."""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns
from uuid import uuid4


def run(backend, repetitions, batch_size):
    sys.path.insert(0, str(Path(backend).resolve()))
    from app import worker
    from app.db import AIJob, Archive, Base, Decision, Outbox, PortraitSnapshot
    from app.main import create_app
    from app.seed import seed
    from app.worker import drain

    if hasattr(worker, "run_ai"):
        run_ai = worker.run_ai
    else:
        from app.jobs import run_ai
    from fastapi.testclient import TestClient
    from sqlalchemy import event, select

    os.environ.update(
        AI_MODE="rules", REVIEW_WORKFLOW="manual", TEACHER_AGENT_MODE="rules"
    )
    with tempfile.TemporaryDirectory() as folder:
        os.chdir(folder)
        app = create_app(f"sqlite:///{folder}/bench.db", Path(folder, "files"))
        Base.metadata.create_all(app.state.engine)
        accounts = seed(app.state.sessions)
        with TestClient(app) as student, TestClient(app) as teacher:
            for client, user in ((student, "student1"), (teacher, "teacher")):
                response = (
                    client.post(
                        "/api/v1/auth/login",
                        json={"username": user, "password": accounts[user]},
                    )
                    .raise_for_status()
                    .json()
                )
                client.headers["X-CSRF-Token"] = response["csrf_token"]
            reviewer = response["user"]["id"]

            def post(client, path, status, **body):
                response = client.post(
                    path, json=body, headers={"Idempotency-Key": str(uuid4())}
                )
                assert response.status_code == status, response.text
                return response.json()

            def capture(operation):
                statements = []

                def count(conn, cursor, statement, parameters, context, executemany):
                    statements.append(statement.split()[0].upper())

                if trace in (True, "active"):
                    event.listen(app.state.engine, "before_cursor_execute", count)
                start = perf_counter_ns()
                try:
                    result = operation()
                    elapsed = (perf_counter_ns() - start) / 1e6
                finally:
                    if trace in (True, "active"):
                        event.remove(app.state.engine, "before_cursor_execute", count)
                metrics.append(
                    [
                        elapsed,
                        len(statements),
                        sum(
                            word in {"UPDATE", "INSERT", "DELETE"}
                            for word in statements
                        ),
                    ]
                )
                return result

            def complete_next(job_id):
                # The worker claims and commits the job. Model and OCR time are outside this benchmark.
                assert run_ai(
                    app.state.sessions,
                    processor=lambda *_: {"automatic_approval": False, "checks": []},
                )
                with app.state.sessions() as session:
                    assert session.get(AIJob, job_id).status == "succeeded"

            def workflow(attachments, *, archive_now=True, probe_active=False):
                ident = post(
                    student,
                    "/api/v1/submissions",
                    201,
                    kind="paper",
                    reviewer_id=reviewer,
                )["id"]
                url = f"/api/v1/submissions/{ident}"
                files = [
                    student.post(
                        url + "/files",
                        files={
                            "file": (
                                f"proof-{i}.pdf",
                                f"%PDF-1.7 fixture {i}".encode(),
                                "application/pdf",
                            ),
                        },
                    )
                    .raise_for_status()
                    .json()["id"]
                    for i in range(attachments)
                ]
                files.reverse()
                student.patch(
                    url + "/draft",
                    json={
                        "expected_lock_version": 0,
                        "form": {
                            "title": "测试论文",
                            "contribution": "实验设计",
                            "publication_status": "accepted",
                            "acceptance_date": "2026-10-20",
                        },
                        "file_ids": files,
                    },
                ).raise_for_status()
                metrics.clear()
                submitted = capture(
                    lambda: post(student, url + "/submit", 202, expected_lock_version=1)
                )
                vid = submitted["version_id"]
                original_id = submitted["ai_job_id"]
                if not probe_active:
                    complete_next(original_id)
                rerun = capture(
                    lambda: post(teacher, url + "/ai-jobs", 202, version_id=vid)
                )
                lock = student.get(url).raise_for_status().json()["lock_version"]
                reused = rerun["id"] == original_id
                if probe_active:
                    complete_next(original_id)
                    if not reused:
                        complete_next(rerun["id"])
                    assert drain(app.state.sessions, limit=1) == 1
                    return {
                        "operation": "active_rerun",
                        "reused": reused,
                        "lock_before": submitted["lock_version"],
                        "lock_after": lock,
                        "sql": metrics[-1][1],
                        "write_sql": metrics[-1][2],
                    }
                assert not reused
                if not archive_now:
                    with app.state.sessions.begin() as session:
                        session.get(Outbox, submitted["event_id"]).status = "done"
                approval = capture(
                    lambda: post(
                        teacher,
                        url + "/decision",
                        200,
                        version_id=vid,
                        expected_lock_version=lock,
                        outcome="approved",
                        opinion="材料完整",
                    )
                )
                assert approval["status"] == "approved"
                complete_next(rerun["id"])
                if not archive_now:
                    return url, submitted, rerun, approval, files
                assert drain(app.state.sessions, limit=1) == 1
                with app.state.sessions() as session:
                    assert session.get(Outbox, submitted["event_id"]).status == "done"
                assert capture(lambda: drain(app.state.sessions, limit=1)) == 1
                verify(url, submitted, rerun, approval, files)
                return list(metrics)

            def verify(url, submitted, rerun, approval, files):
                vid = submitted["version_id"]
                detail = student.get(url).raise_for_status().json()
                assert detail["status"] == "archived"
                assert detail["effective_archive"]["version_id"] == vid
                with app.state.sessions() as session:
                    archive = session.get(Archive, detail["effective_archive_id"])
                    assert archive.decision_id == approval["id"]
                    assert session.get(Decision, approval["id"]).version_id == vid
                    assert session.get(Outbox, submitted["event_id"]).status == "done"
                    snapshot = session.scalars(
                        select(PortraitSnapshot).where(
                            PortraitSnapshot.archive_id == archive.id,
                        )
                    ).one()
                    assert [
                        entry["file_id"] for entry in snapshot.payload["files"]
                    ] == files
                    original = session.get(AIJob, submitted["ai_job_id"])
                    retry = session.get(AIJob, rerun["id"])
                    assert original.input_hash == retry.input_hash
                    assert original.input_pack == retry.input_pack

            def batch(attachments):
                prepared = [
                    workflow(attachments, archive_now=False) for _ in range(batch_size)
                ]
                start = perf_counter_ns()
                drained = drain(app.state.sessions, limit=batch_size)
                elapsed = (perf_counter_ns() - start) / 1e9
                assert drained == batch_size
                for record in prepared:
                    verify(*record)
                return drained / elapsed

            metrics = []
            print("ready", flush=True)
            for line in sys.stdin:
                attachments, trace = json.loads(line)
                if trace == "batch":
                    print(json.dumps(batch(attachments)), flush=True)
                    continue
                if trace in (True, "active"):
                    print(
                        json.dumps(
                            workflow(attachments, probe_active=trace == "active")
                        ),
                        flush=True,
                    )
                    continue
                results = [workflow(attachments) for _ in range(repetitions)]
                print(json.dumps(results), flush=True)
        app.state.engine.dispose()


def compare(backends, rounds, repetitions, batch_size):
    with tempfile.TemporaryDirectory() as sandbox:
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    __file__,
                    "--child",
                    str(Path(backend).resolve()),
                    "--repetitions",
                    str(repetitions),
                    "--batch-size",
                    str(batch_size),
                ],
                cwd=sandbox,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            for backend in backends
        ]
        try:
            assert all(proc.stdout.readline().strip() == "ready" for proc in processes)

            def request(proc, attachments, trace):
                proc.stdin.write(json.dumps([attachments, trace]) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            for attachments in (1, 20):
                samples = [[] for _ in processes]
                for proc in processes:
                    request(proc, attachments, False)
                for round_number in range(rounds):
                    order = range(len(processes))
                    if round_number % 2:
                        order = reversed(order)
                    for side in order:
                        samples[side].extend(
                            request(processes[side], attachments, False)
                        )
                for backend, proc, side in zip(backends, processes, samples):
                    active = request(proc, attachments, "active")
                    print(
                        json.dumps({"backend": backend, "files": attachments, **active})
                    )
                    sql_counts = request(proc, attachments, True)
                    for operation, observations, (_, sql, writes) in zip(
                        ("submit", "rerun", "decision", "archive"),
                        zip(*side),
                        sql_counts,
                    ):
                        times = [entry[0] for entry in observations]
                        print(
                            json.dumps(
                                {
                                    "backend": backend,
                                    "files": attachments,
                                    "operation": operation,
                                    "requests": len(times),
                                    "sql": sql,
                                    "write_sql": writes,
                                    "median_ms": round(statistics.median(times), 3),
                                    "min_ms": round(min(times), 3),
                                    "max_ms": round(max(times), 3),
                                }
                            )
                        )
            if batch_size:
                samples = [[] for _ in processes]
                for round_number in range(rounds):
                    order = range(len(processes))
                    if round_number % 2:
                        order = reversed(order)
                    for side in order:
                        samples[side].append(request(processes[side], 20, "batch"))
                for backend, side in zip(backends, samples):
                    print(
                        json.dumps(
                            {
                                "backend": backend,
                                "files": 20,
                                "operation": "drain_batch",
                                "events_per_round": batch_size,
                                "rounds": len(side),
                                "median_events_per_sec": round(
                                    statistics.median(side), 1
                                ),
                                "min_events_per_sec": round(min(side), 1),
                                "max_events_per_sec": round(max(side), 1),
                            }
                        )
                    )
        finally:
            for proc in processes:
                proc.stdin.close()
                proc.wait(timeout=30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backends", nargs="*")
    parser.add_argument("--child")
    parser.add_argument("--batch-size", type=int, default=12)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    if args.child:
        run(args.child, args.repetitions, args.batch_size)
    else:
        if not args.backends:
            parser.error("provide at least one checkout's backend path")
        compare(args.backends, args.rounds, args.repetitions, args.batch_size)
