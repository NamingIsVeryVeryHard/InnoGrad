"""Run synthetic teacher acceptance against an isolated backend and React build."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import hashlib
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, mkdtemp
from threading import Thread
import time
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from sqlalchemy import inspect, select

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
TEST_CLOCK = datetime(2026, 11, 22, 12, tzinfo=timezone.utc)


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return TEST_CLOCK.astimezone(tz) if tz else TEST_CLOCK.replace(tzinfo=None)


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def unpack_and_build(home, commit, output, suite, *, without_answer_design=False):
    if commit == 'worktree':
        files = subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                                         '--', 'backend', 'frontend'], cwd=REPO).decode().split('\0')
        manifest = {}
        for name in sorted(files):
            source = REPO / name
            if not source.is_file() or source.is_symlink() or source.name.startswith('.env'):
                continue
            target = home / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if without_answer_design and name == 'backend/skills/teacher-answer-design/SKILL.md':
                # Only the isolated control build omits the design guidance.
                target.write_text('', encoding='utf-8')
            else:
                shutil.copyfile(source, target)
            manifest[name] = hashlib.sha256(target.read_bytes()).hexdigest()
        save(output / 'source.json', {'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'],
             cwd=REPO, text=True).strip(), 'sha256': manifest})
    else:
        archive = home / 'source.tar'
        with archive.open('wb') as stream:
            subprocess.run(['git', 'archive', commit, 'backend', 'frontend'],
                           cwd=REPO, stdout=stream, check=True)
        with tarfile.open(archive) as source:
            source.extractall(home, filter='data')
    frontend = home / "frontend"
    modules = REPO / "frontend/node_modules"
    (frontend / "node_modules").symlink_to(modules, target_is_directory=True)
    if suite == 'agent':
        shutil.copyfile(HERE / 'build_agent.mjs', frontend / 'build_agent.mjs')
        subprocess.run(['node', 'build_agent.mjs'], cwd=frontend, check=True)
    else:
        subprocess.run(['node', str(modules / 'vite/bin/vite.js'), 'build', '--configLoader', 'runner'],
                       cwd=frontend, check=True)


def harness_environment():
    mode = os.getenv("AI_MODE", "pi")
    if mode not in {"pi", "dsh"}:
        raise RuntimeError("Teacher acceptance requires AI_MODE=pi or dsh")
    required = ("AI_BASE_URL", "AI_MODEL", "AI_API_KEY")
    missing = [key for key in required if not os.getenv(key, "").strip()]
    if missing:
        raise RuntimeError("Missing harness configuration: " + ", ".join(missing))
    keys = (*required, f"{mode.upper()}_BIN", "AI_ALLOW_INTERNAL_HTTP")
    return {"AI_MODE": mode, "AI_API": os.getenv("AI_API", os.getenv("PI_API", "openai-completions")),
            **{key: os.environ[key] for key in keys if key in os.environ}}


@contextmanager
def api_runtime(home, db_path, listener, url, harness, trace):
    from receipt_trace import BoundaryCapture, MCP_PATH

    os.environ.update(
        PYTHON_DOTENV_DISABLED="1", DATABASE_URL=f"sqlite:///{db_path}", FILE_ROOT=str(home / "files"),
        REVIEW_WORKFLOW="manual", COOKIE_SECURE="0",
        TEACHER_AGENT_MCP_URL=url + MCP_PATH,
        TEACHER_AGENT_TIMEOUT_SECONDS="120", **harness,
    )
    sys.path.insert(0, str(home / "backend"))
    from app import db, main
    from app.teacher_agent import conversation

    app = main.app
    app.add_middleware(BoundaryCapture, trace=trace)
    with patch.object(db, "datetime", FixedDatetime), patch.object(main, "datetime", FixedDatetime), \
            patch.object(conversation, "datetime", FixedDatetime):
        db.Base.metadata.create_all(app.state.engine)
        query_tables = {name for name in inspect(app.state.engine).get_table_names() if name.startswith("query_")}
        assert query_tables == {"query_conversation", "query_run"}, query_tables
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="critical",
                                               timeout_graceful_shutdown=3))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("FastAPI failed to start.")
                time.sleep(0.05)
            yield app.state.sessions
        finally:
            server.should_exit = True
            thread.join(timeout=6)
            app.state.engine.dispose()


def request(client, method, path, *, status=200, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.status_code != status:
        raise RuntimeError(f"Fixture {method} returned {response.status_code}, expected {status}.")
    return response.json()


def post(client, path, body, *, status=200):
    return request(client, "POST", path, status=status, json=body,
                   headers={"Idempotency-Key": uuid4().hex})


def login(stack, url, username, password):
    client = stack.enter_context(httpx.Client(base_url=url, trust_env=False, timeout=30))
    result = post(client, "/api/v1/auth/login", {"username": username, "password": password})
    client.headers["X-CSRF-Token"] = result["csrf_token"]
    return client, result["user"]["id"]


def add_record(student, teacher, teacher_id, kind, form, *, approved=True):
    submission = post(student, "/api/v1/submissions", {"kind": kind, "reviewer_id": teacher_id}, status=201)
    path = f"/api/v1/submissions/{submission['id']}"
    proof = request(student, "POST", f"{path}/files", status=201, files={
        "file": ("synthetic-proof.pdf", b"%PDF-1.7 teacher acceptance fixture", "application/pdf"),
    })
    request(student, "PATCH", f"{path}/draft", json={
        "expected_lock_version": 0, "file_ids": [proof["id"]],
        "form": form,
        **({"file_roles": {proof["id"]: "award_certificate"}} if kind == "competition" else {}),
    })
    submitted = post(student, f"{path}/submit", {"expected_lock_version": 1}, status=202)
    if approved:
        post(teacher, f"{path}/decision", {
            "expected_lock_version": 2, "version_id": submitted["version_id"],
            "outcome": "approved", "opinion": "合成测试材料",
        })


def add_paper(student, teacher, teacher_id, title, status, dates, *, approved=True):
    add_record(student, teacher, teacher_id, 'paper', {
        'title': title, 'contribution': '合成测试材料', 'publication_status': status, **dates,
    }, approved=approved)


def archive_rows(connection, actor_id):
    return [dict(row) for row in connection.execute("""
        SELECT submission.id AS id, owner.id AS owner, owner.name, profile.degree,
               archive.id AS archive_id, version.id AS version_id, decision.id AS decision_id,
               submission.kind, profile.year,
               coalesce(json_extract(version.snapshot, '$.form.title'),
                        json_extract(version.snapshot, '$.form.competition_name')) AS title,
               json_extract(version.snapshot, '$.form.publication_status') AS status,
               CASE json_extract(version.snapshot, '$.form.publication_status')
                   WHEN 'submitted' THEN json_extract(version.snapshot, '$.form.submission_date')
                   WHEN 'accepted' THEN json_extract(version.snapshot, '$.form.acceptance_date')
                   WHEN 'published' THEN json_extract(version.snapshot, '$.form.publication_date')
                   ELSE json_extract(version.snapshot, '$.form.award_date')
               END AS date
        FROM submissions AS submission
        JOIN users AS owner ON owner.id = submission.student_id
        JOIN student_profiles AS profile ON profile.user_id = owner.id
        JOIN archives AS archive ON archive.id = submission.effective_archive_id
        JOIN submission_versions AS version ON version.id = archive.version_id
            AND version.submission_id = submission.id
        JOIN review_decisions AS decision ON decision.id = archive.decision_id
            AND decision.version_id = version.id AND decision.outcome = 'approved'
        WHERE submission.kind IN ('paper', 'competition') AND EXISTS (
            SELECT 1 FROM supervisions AS supervision
            WHERE supervision.student_id = owner.id AND supervision.teacher_id = ?
                AND supervision.valid_from <= ?
                AND (supervision.valid_to IS NULL OR supervision.valid_to > ?)
        )
    """, (actor_id, TEST_CLOCK.isoformat(), TEST_CLOCK.isoformat()))]


def aggregate(rows, filters):
    groups = {}
    for status in {row["status"] for row in rows}:
        matching = [row for row in rows if row["status"] == status]
        groups[status] = [len(matching), len({row["owner"] for row in matching})]
    return {"rows": rows, "total": len(rows), "students": len({row["owner"] for row in rows}),
            "groups": groups, "filters": filters}


def seed(stack, sessions, db_path, url, extended=False):
    from app.db import StudentProfile, Supervision, User
    from app.seed import seed as seed_accounts
    from app.worker import drain

    year = TEST_CLOCK.astimezone(ZoneInfo("Asia/Shanghai")).year
    previous = year - 1
    accounts = seed_accounts(sessions)
    teacher, teacher_id = login(stack, url, "teacher", accounts["teacher"])
    with sessions.begin() as session:
        users = session.scalars(select(User).where(User.role == "student")).all()
        by_degree = {session.get(StudentProfile, user.id).degree: user for user in users}
        doctoral, masters = by_degree["博士"], by_degree["硕士"]
        doctoral.name, masters.name = "联调学生甲", "联调学生乙"
        session.get(StudentProfile, doctoral.id).year = f"{year}级"
        session.get(StudentProfile, masters.id).year = f"{previous}级"
        doctoral_id, doctoral_login, masters_login = doctoral.id, doctoral.username, masters.username
        manager_id = session.scalar(select(User.id).where(User.username == "manager"))
        if extended:
            reviewer = User(username='outside_teacher', name='合成外组教师', role='teacher',
                            password_hash=doctoral.password_hash)
            session.add(reviewer)
            session.flush()
            for number, degree in [('synth03', '博士'), ('synth04', '硕士'), ('synth05', '硕士')]:
                user = User(username=number, name='联调同名' if number != 'synth05' else '合成外组学生',
                            role='student', password_hash=doctoral.password_hash)
                session.add(user)
                session.flush()
                session.add(StudentProfile(user_id=user.id, number=number, degree=degree, major='智能教育',
                                           year=f'{previous}级', direction='待补录', stage='待补录'))
                session.add(Supervision(teacher_id=reviewer.id if number == 'synth05' else teacher_id,
                                        student_id=user.id, valid_from=TEST_CLOCK.isoformat()))
    doctoral_client, _ = login(stack, url, doctoral_login, accounts[doctoral_login])
    masters_client, _ = login(stack, url, masters_login, accounts[masters_login])
    for student, title, status, dates in [
        (doctoral_client, "合成甲当年发表", "published",
         {"publication_date": f"{year}-03-14", "acceptance_date": f"{previous}-12-15"}),
        (doctoral_client, "合成甲当年发表", "published", {"publication_date": f"{year}-03-14"}),
        (doctoral_client, "合成甲当年录用", "accepted",
         {"acceptance_date": f"{year}-04-02", "submission_date": f"{previous}-11-03"}),
        (doctoral_client, "合成甲上年发表", "published", {"publication_date": f"{previous}-12-20"}),
        (masters_client, "合成乙当年发表", "published", {"publication_date": f"{year}-05-09"}),
        (masters_client, "合成乙当年投稿", "submitted", {"submission_date": f"{year}-06-11"}),
        (masters_client, "合成乙上年发表", "published", {"publication_date": f"{previous}-11-30"}),
    ]:
        add_paper(student, teacher, teacher_id, title, status, dates)
    add_paper(doctoral_client, teacher, teacher_id, "合成甲未批准", "published",
              {"publication_date": f"{year}-07-01"}, approved=False)
    if extended:
        add_record(doctoral_client, teacher, teacher_id, 'competition', {
            'competition_name': '合成建模竞赛', 'organizer': '合成学会', 'award_level': '校级一等奖',
            'award_date': f'{year}-10-15', 'team_members': '联调学生甲', 'my_role': '队长，负责建模',
            'publicity_url': '', 'description': '合成竞赛材料',
        })
        reviewer_client, reviewer_id = login(stack, url, 'outside_teacher', accounts[doctoral_login])
        outside, _ = login(stack, url, 'synth05', accounts[doctoral_login])
        add_paper(outside, reviewer_client, reviewer_id, '外组机密样本', 'published', {'publication_date': f'{year}-03-14'})
    drain(sessions)

    dates = {"field": "status_date", "from": f"{year}-01-01", "to": f"{year}-12-31"}
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        archives = archive_rows(connection, teacher_id)
        teacher_rows = [r for r in archives if r['kind'] == 'paper']
        manager_rows = [r for r in archive_rows(connection, manager_id) if r['kind'] == 'paper']
        outside_rows = archive_rows(connection, reviewer_id) if extended else []
    if extended:
        assert len(archives) == 8 and [r['title'] for r in outside_rows] == ['外组机密样本']
        assert all(r['title'] != '外组机密样本' for r in archives)
    annual = [row for row in teacher_rows if dates["from"] <= row["date"] <= dates["to"]]
    doctoral = [row for row in annual if row["degree"] == "博士"]
    drill = [row for row in doctoral if row["status"] == "published"]
    assert len(drill) >= 2 and len({(row["title"], row["owner"]) for row in drill}) < len(drill)
    assert {row["status"] for row in annual} == {"submitted", "accepted", "published"}
    expected = {
        'archives': archives,
        "dates": dates, "clock": TEST_CLOCK.isoformat(), "overview": aggregate(annual, []),
        "doctoral": aggregate(doctoral, ["degree:eq:博士"]), "drill": drill,
        "studentName": "联调学生甲", "studentId": doctoral_id,
        "namedPapers": [row["title"] for row in teacher_rows
                        if row["owner"] == doctoral_id and row["status"] == "published"],
        "published": [row["title"] for row in manager_rows if row["status"] == "published"
                      and dates["from"] <= row["date"] <= dates["to"]],
    }
    return teacher_id, {
        "accounts": {key: accounts[key] for key in ("teacher", "manager", doctoral_login)},
        "studentLogin": doctoral_login, "fixture": expected,
    }


def main():
    from receipt_trace import ReceiptTrace

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--invalid-receipt", action="store_true",
                        help="Inject one empty paper receipt and verify the first turn returns the expected 502.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--commit', default='HEAD')
    source.add_argument('--worktree', action='store_true')
    parser.add_argument('--suite', choices=['paper', 'agent', 'rpc'], default='paper')
    parser.add_argument('--cases', help='Comma-separated agent scenario IDs. Includes preceding turns in a sequence.')
    parser.add_argument('--without-answer-design', action='store_true',
                        help='Run a worktree control with the same AgentAnswer protocol but no design skill.')
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.without_answer_design and not args.worktree:
        parser.error('--without-answer-design requires --worktree')
    if (args.suite != 'paper' and args.invalid_receipt) or (args.cases and args.suite != 'agent'):
        parser.error('--invalid-receipt requires paper and --cases requires agent')
    harness = harness_environment()
    for key in tuple(os.environ):
        if key.startswith(("TEACHER_AGENT_", "AI_")) or key in {"PI_BIN", "DSH_BIN", "PI_API"}:
            del os.environ[key]
    commit = 'worktree' if args.worktree else subprocess.check_output(["git", "rev-parse", "--verify", f"{args.commit}^{{commit}}"],
                                     cwd=REPO, text=True).strip()
    output = args.output.resolve() if args.output else Path(mkdtemp(prefix="innograd-paper-acceptance-"))
    if args.output:
        output.mkdir(mode=0o700, parents=True)
    print(f"Testing commit {commit}. Evidence: {output}", flush=True)
    trace = ReceiptTrace(output, args.invalid_receipt, args.suite)
    try:
        summary = run(args, commit, output, harness, trace)
    finally:
        traced = trace.verify()
    passed = summary["browser_returncode"] == 0 and summary["browser_checks"] > 0 and traced
    save(output / "run-summary.json", {
        'suite': args.suite, 'ai_mode': harness['AI_MODE'], 'receipt_checks': traced,
        'answer_design': not args.without_answer_design, 'model': harness['AI_MODEL'],
        "commit": commit, "status": "passed" if passed else "failed",
        "test_clock": TEST_CLOCK.isoformat(), "invalid_receipt": args.invalid_receipt, **summary,
    })
    print(f"Real MCP calls: {summary['mcp_calls']}. Summary: {output / 'run-summary.json'}", flush=True)
    return 0 if passed else summary["browser_returncode"] or 1


def run(args, commit, output, harness, trace):
    with TemporaryDirectory(prefix="innograd-paper-runtime-") as workdir, ExitStack() as stack:
        home = Path(workdir)
        suite = getattr(args, 'suite', 'paper')
        unpack_and_build(home, commit, output, suite,
                         without_answer_design=getattr(args, 'without_answer_design', False))
        db_path = home / "fixture.db"
        listener = stack.enter_context(socket.socket())
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        browser_env = os.environ.copy()
        sessions = stack.enter_context(api_runtime(home, db_path, listener, url, harness, trace))
        teacher_id, inputs = seed(stack, sessions, db_path, url, extended=suite == 'agent')
        save(output / 'sql-evidence.json', inputs['fixture']['archives'])
        print("Independent archived roster ready. Starting Chromium.", flush=True)
        browser = subprocess.run(
            ["node", str(HERE / "browser_acceptance.cjs")], cwd=home,
            env={**browser_env, "NODE_PATH": os.environ.get(
                'PLAYWRIGHT_NODE_PATH', str(REPO / 'frontend/node_modules')),
                'TEST_SUITE': suite, 'TEST_ENGINE': harness['AI_MODE'],
                'TEST_CASES': getattr(args, 'cases', None) or '',
                "TEST_WORKSPACE_URL": url, "TEST_FIXTURE_DB": str(db_path),
                "TEST_TEACHER_ID": teacher_id, "EVIDENCE_DIR": str(output),
                "TEST_INVALID_RECEIPT": "1" if args.invalid_receipt else "0"},
            text=True, input=json.dumps(inputs, ensure_ascii=False), capture_output=True,
        )
        for stream, text in (("stdout", browser.stdout), ("stderr", browser.stderr)):
            sanitized = text.replace(url, "<local-origin>")
            (output / f"browser.{stream}.log").write_text(sanitized, encoding="utf-8")
            print(sanitized, end="", file=getattr(sys, stream), flush=True)
        trace.verify_database(db_path)
        observations = output / "browser-observations.json"
        checks = json.loads(observations.read_text(encoding="utf-8"))["checks"] if observations.exists() else []
        return {
            "browser_checks": len(checks),
            "browser_passed": sum(check["pass"] for check in checks), "browser_returncode": browser.returncode,
            'mcp_calls': trace.calls, 'mcp_paper_calls': trace.paper_calls,
            "published_drill_rows": len(inputs["fixture"]["drill"]),
        }


if __name__ == "__main__":
    raise SystemExit(main())
