#!/usr/bin/env python3
"""Replay the R5 scenario on temporary copies of a pre-refactor SQLite database."""

import argparse
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

PAPER = """
SELECT s.id AS submission_id, s.student_id, s.reviewer_id AS teacher_id,
       v.id AS version_id, a.id AS archive_id, p.id AS snapshot_id,
       v.snapshot, f.id AS file_id, f.sha256, st.username AS student_login,
       t.username AS teacher_login
FROM submissions AS s
JOIN archives AS a ON a.id = s.effective_archive_id
JOIN submission_versions AS v ON v.id = a.version_id
JOIN portrait_snapshots AS p ON p.archive_id = a.id
JOIN json_each(v.snapshot, '$.file_ids') AS vf
JOIN files AS f ON f.id = vf.value AND f.submission_id = s.id
JOIN supervisions AS h ON h.student_id = s.student_id AND h.teacher_id = s.reviewer_id
JOIN users AS t ON t.id = h.teacher_id
JOIN users AS st ON st.id = s.student_id
WHERE s.kind = 'paper' AND s.status = 'archived' AND h.valid_to IS NULL
  AND t.role = 'teacher' AND t.enabled = 1 AND st.enabled = 1
ORDER BY s.id, f.id
LIMIT 1
"""


def run(repo, env, module, *args, quiet=False):
    subprocess.run(
        [sys.executable, "-m", module, *map(str, args)],
        cwd=repo / "backend",
        env=env,
        check=True,
        timeout=90,
        stdout=subprocess.DEVNULL if quiet else None,
    )


def backup(repo, env, source, dest):
    run(
        repo,
        env,
        "app.backup",
        "create",
        "--database",
        source / "database.sqlite",
        "--files",
        source / "files",
        "--destination",
        dest,
    )


def restore(repo, env, source, dest):
    run(repo, env, "app.backup", "restore", "--bundle", source, "--destination", dest)


def offline_env(storage):
    return {
        **{
            key: os.environ[key]
            for key in ("PATH", "HOME", "SYSTEMROOT")
            if key in os.environ
        },
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
        "DATABASE_URL": f"sqlite:///{storage / 'database.sqlite'}",
        "FILE_ROOT": str(storage / "files"),
        "AI_MODE": "rules",
        "TEACHER_AGENT_MODE": "rules",
        "REVIEW_WORKFLOW": "manual",
        "COOKIE_SECURE": "0",
    }


def seed_bundle(baseline, scratch):
    source = scratch / "seed"
    source.mkdir()
    env = offline_env(source)
    run(baseline, env, "alembic", "upgrade", "head")
    run(baseline, env, "app.seed", quiet=True)
    run(
        baseline,
        env,
        "app.seed_scenarios",
        "--bundle",
        scratch / "accounts",
        quiet=True,
    )
    bundle = scratch / "seed-bundle"
    backup(baseline, env, source, bundle)
    return bundle


def install_test_logins(db_path):
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        paper = db.execute(PAPER).fetchone()
        if paper is None:
            raise ValueError(
                "Legacy fixture needs an archived paper, an attachment, and a scoped teacher"
            )
        manager = db.execute(
            "SELECT id, username FROM users WHERE role = 'manager' AND enabled = 1 ORDER BY id LIMIT 1"
        ).fetchone()
        if manager is None:
            raise ValueError("Legacy fixture needs an enabled manager")
        users = (manager["id"], paper["teacher_id"], paper["student_id"])
        password = secrets.token_urlsafe(24)
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), 310_000
        ).hex()
        db.executemany(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            [(f"{salt}${digest}", user_id) for user_id in users],
        )
    return paper, manager["username"], password


def request(client, method, path, status=200, **kwargs):
    headers = {"Idempotency-Key": str(uuid4())} if method == "POST" else {}
    response = client.request(method, path, headers=headers, **kwargs)
    if response.status_code != status:
        raise AssertionError(
            f"{method} {path} returned {response.status_code}; expected {status}"
        )
    return response


def login(app, username, password):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    auth = request(
        client,
        "POST",
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    ).json()
    client.headers["X-CSRF-Token"] = auth["csrf_token"]
    return client


def verify_paper(teacher, paper):
    detail = request(
        teacher, "GET", f"/api/v1/submissions/{paper['submission_id']}"
    ).json()
    assert detail["status"] == "archived"
    assert detail["effective_archive_id"] == paper["archive_id"]
    version = next(v for v in detail["versions"] if v["id"] == paper["version_id"])
    assert version["snapshot"] == json.loads(paper["snapshot"])
    portrait = request(
        teacher, "GET", f"/api/v1/students/{paper['student_id']}/portrait"
    ).json()
    record = next(
        r for r in portrait["records"] if r["archive_id"] == paper["archive_id"]
    )
    assert record["snapshot_id"] == paper["snapshot_id"]
    assert record["version_id"] == paper["version_id"]
    assert any(f["file_id"] == paper["file_id"] for f in record["files"])
    attachment = request(teacher, "GET", f"/api/v1/files/{paper['file_id']}/download")
    assert hashlib.sha256(attachment.content).hexdigest() == paper["sha256"]


def import_student(manager, paper):
    number = f"r5-{uuid4().hex[:10]}"
    row = {
        "name": "R5合成学生",
        "number": number,
        "year": "2026级",
        "major": "合成专业",
        "direction": "兼容验证",
        "teacher_id": paper["teacher_id"],
    }
    preview = request(
        manager, "POST", "/api/v1/student-imports", 201, json={"rows": [row]}
    ).json()
    assert preview["valid"]
    commit = f"/api/v1/student-imports/{preview['id']}/commit"
    request(manager, "POST", commit, json={})
    request(manager, "POST", commit, 409, json={})
    return number


def approve_paper(student, teacher, teacher_id, proof):
    submission = request(
        student,
        "POST",
        "/api/v1/submissions",
        201,
        json={"kind": "paper", "reviewer_id": teacher_id},
    ).json()
    url = f"/api/v1/submissions/{submission['id']}"
    file_id = request(
        student,
        "POST",
        url + "/files",
        201,
        files={"file": ("r5.pdf", proof.read_bytes(), "application/pdf")},
    ).json()["id"]
    request(
        student,
        "PATCH",
        url + "/draft",
        json={
            "expected_lock_version": submission["lock_version"],
            "file_ids": [file_id],
            "form": {
                "title": "R5 合成论文",
                "contribution": "合成实验设计",
                "publication_status": "accepted",
                "acceptance_date": "2026-10-20",
            },
        },
    )
    submitted = request(
        student,
        "POST",
        url + "/submit",
        202,
        json={
            "expected_lock_version": submission["lock_version"] + 1,
        },
    ).json()
    request(
        teacher,
        "POST",
        url + "/decision",
        json={
            "expected_lock_version": submitted["lock_version"],
            "version_id": submitted["version_id"],
            "outcome": "approved",
            "opinion": "合成验证",
        },
    )
    assert request(student, "GET", url).json()["status"] == "approved"
    return url


def verify_export(teacher, export_url, paper):
    assert request(teacher, "GET", export_url).json()["status"] == "succeeded"
    export = request(teacher, "GET", export_url + "/download").json()
    assert len(export["records"]) == 1
    record = export["records"][0]
    for key in ("submission_id", "archive_id", "version_id"):
        assert record[key] == paper[key]
    assert record["snapshot"] == json.loads(paper["snapshot"])
    assert any(
        f["file_id"] == paper["file_id"] and f["sha256"] == paper["sha256"]
        for f in record["files"]
    )
    return export


def ask_teacher(teacher):
    base = "/api/v1/teacher-agent"
    conversation = request(
        teacher, "POST", base + "/conversations", 201, json={}
    ).json()
    url = f"{base}/conversations/{conversation['id']}"
    result = request(
        teacher,
        "POST",
        url + "/turns",
        json={
            "expected_lock_version": 0,
            "input": {"mode": "natural_language", "message": "论文发表情况怎么样？"},
        },
    ).json()
    assert result["turn"]["status"] == "succeeded"
    assert result["result"]["applied_query"]["group_by"] == ["publication_status"]
    return url, f"{base}/runs/{result['result']['query_run_id']}"


def replay(repo, bundle, scratch):
    working, saved, restored = (
        scratch / name for name in ("working", "backup", "restored")
    )
    env = offline_env(working)
    restore(repo, env, bundle, working)
    paper, manager_name, password = install_test_logins(working / "database.sqlite")
    run(repo, env, "alembic", "upgrade", "head")

    # Child startup and both app instances use only the temporary data paths.
    os.environ.clear()
    os.environ.update(env)
    sys.path.insert(0, str(repo / "backend"))
    from app.main import create_app
    from fastapi.testclient import TestClient

    app = create_app(env["DATABASE_URL"], working / "files")
    with TestClient(app) as public:
        assert request(public, "GET", "/health").json()["status"] == "ok"
        assert (
            "text/html" in request(public, "GET", "/prototype/").headers["content-type"]
        )
    with (
        login(app, paper["teacher_login"], password) as teacher,
        login(app, manager_name, password) as manager,
        login(app, paper["student_login"], password) as student,
    ):
        verify_paper(teacher, paper)
        number = import_student(manager, paper)
        assert any(
            s["number"] == number
            for s in request(teacher, "GET", "/api/v1/students").json()
        )
        warnings = request(teacher, "GET", "/api/v1/warnings").json()
        assert isinstance(warnings, list)
        conversation_url, run_url = ask_teacher(teacher)
        request(student, "GET", run_url, 403)
        request(teacher, "GET", run_url)
        job = request(
            teacher,
            "POST",
            "/api/v1/exports",
            202,
            json={"submission_ids": [paper["submission_id"]]},
        ).json()
        assert job["status"] == "queued"
        export_url = f"/api/v1/exports/{job['id']}"
        request(teacher, "GET", export_url + "/download", 409)
        proof = repo / "fixtures/paper-external-article/proof-acceptance.pdf"
        new_paper_url = approve_paper(student, teacher, paper["teacher_id"], proof)
        run(repo, env, "app.worker", "--once")
        archived = request(student, "GET", new_paper_url).json()
        assert archived["status"] == "archived" and archived["effective_archive_id"]
        export = verify_export(teacher, export_url, paper)
        request(student, "GET", export_url + "/download", 404)
    app.state.engine.dispose()
    print(
        "PASS legacy workbench, student import, paper, attachment, portrait, warnings, Q&A, worker export"
    )

    backup(repo, env, working, saved)
    restore(repo, env, saved, restored)
    app = create_app(offline_env(restored)["DATABASE_URL"], restored / "files")
    with login(app, paper["teacher_login"], password) as teacher:
        verify_paper(teacher, paper)
        assert verify_export(teacher, export_url, paper) == export
        history = request(teacher, "GET", conversation_url).json()
        assert history["conversation"]["turn_count"] == 1
        assert history["turns"][0]["run_id"] == run_url.rsplit("/", 1)[-1]
        request(teacher, "GET", run_url)
        assert any(
            s["number"] == number
            for s in request(teacher, "GET", "/api/v1/students").json()
        )
    app.state.engine.dispose()
    print(
        "PASS backup and restore preserve archived paper, attachment, portrait, export, student, and Q&A run"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "target", type=Path, help="Target checkout or archive with frontend/dist built"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--legacy-bundle", type=Path, help="Existing app.backup bundle, read only"
    )
    source.add_argument(
        "--baseline",
        type=Path,
        help="Archived baseline used to seed a synthetic legacy bundle",
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="innograd-r5-") as tmp:
        scratch = Path(tmp)
        bundle = (
            args.legacy_bundle.resolve()
            if args.legacy_bundle
            else seed_bundle(args.baseline.resolve(), scratch)
        )
        replay(args.target.resolve(), bundle, scratch)


if __name__ == "__main__":
    main()
