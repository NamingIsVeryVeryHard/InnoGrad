"""Resume material intake from a new login, including the final business receipt."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from secrets import token_hex

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Client
from sqlalchemy.orm import Session, sessionmaker
from test_mcp_gateway import OBJECT, OBJECTS, AppEnv, call, token
from test_mcp_portfolio import portfolio_document, start_import

from app.db import LoginSession, User
from app.intake import dispatch, jobs
from app.intake.storage import PDF

PROOFS = Path(__file__).resolve().parents[3] / "fixtures" / "paper-external-article"


def second_device(env: AppEnv, account: str) -> Client:
    app, _, ids = env
    factory: sessionmaker[Session] = app.state.sessions
    cookie, csrf = token_hex(32), token_hex(24)
    now = datetime.now(UTC)
    with factory.begin() as session:
        session.add(
            LoginSession(
                token_hash=sha256(cookie.encode()).hexdigest(),
                user_id=ids[account],
                csrf=csrf,
                last_activity_at=now.isoformat(),
                expires_at=(now + timedelta(hours=1)).isoformat(),
            )
        )
    return TestClient(app, cookies={"session": cookie}, headers={"X-CSRF-Token": csrf})


def process(app: FastAPI) -> None:
    assert jobs.run_one(
        app.state.sessions, app.state.test_file_root, dispatch.process, dispatch.resolve
    )


def test_teacher_resumes_namesakes_and_duplicate_files(app_env: AppEnv) -> None:
    app, clients, ids = app_env
    factory: sessionmaker[Session] = app.state.sessions
    with factory.begin() as session:
        session.get_one(User, ids["student2"]).name = "演示学生一"
    resume = portfolio_document("个人简历", 姓名="演示学生一", 技能="Python")
    report = portfolio_document(
        "中期报告", 姓名="演示学生一", 学号="student2", 已完成工作="完成实验"
    )
    first = clients["teacher"]
    job_id = start_import(app, first, resume, report, ("copy.docx", *resume[1:]))
    device = second_device(app_env, "teacher")
    auth = token(device)
    history = call(device, auth, "get_import_history")
    (job,) = OBJECTS.validate_python(history["items"])
    assert job["job_id"] == job_id
    page = call(device, auth, "preview_import", job_id=job_id)
    assert page["counts"] == {"review": 1, "duplicate": 1, "create": 1}
    (pending,) = [
        item
        for item in OBJECTS.validate_python(page["items"])
        if item["action"] == "review"
    ]
    assert {
        row["student_number"] for row in OBJECTS.validate_python(pending["candidates"])
    } == {"student1", "student2"}
    correction = {
        "job_id": job_id,
        "expected_version": page["version"],
        "resolutions": [{"key": pending["key"], "student_numbers": ["student1"]}],
        "idempotency_key": "assign",
    }
    fixed = call(device, auth, "resolve_conflicts", **correction)
    assert fixed["counts"] == {"duplicate": 1, "create": 2}
    assert call(first, {}, "resolve_conflicts", **correction) == fixed
    stale = {**correction, "idempotency_key": "stale-device"}
    assert call(first, {}, "resolve_conflicts", **stale)["status"] == 409
    assert (
        call(device, auth, "get_student_portfolio", student_number="student1")["items"]
        == []
    )
    apply = {
        "job_id": job_id,
        "expected_version": fixed["version"],
        "idempotency_key": "apply",
    }
    receipt = call(device, auth, "apply_import", **apply)
    assert receipt["counts"] == {"duplicate": 1, "applied": 2}
    assert call(first, {}, "apply_import", **apply) == receipt
    for number, kind in (("student1", "resume"), ("student2", "progress")):
        portfolio = call(device, auth, "get_student_portfolio", student_number=number)
        (entry,) = OBJECTS.validate_python(portfolio["items"])
        assert entry["kind"] == kind


def test_student_resumes_pdf_and_personally_confirms_once(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    first = clients["student1"]
    auth = token(first)
    ticket = call(first, auth, "prepare_upload", idempotency_key="proofs")
    files: list[str] = []
    for proof in ("article-page", "author-order", "acceptance"):
        path = PROOFS / f"proof-{proof}.pdf"
        upload = first.post(
            str(ticket["file_upload_url"]),
            files={"file": (path.name, path.read_bytes(), PDF)},
        )
        files.append(
            str(OBJECT.validate_json(upload.raise_for_status().content)["file_id"])
        )
    start = {
        "upload_id": ticket["upload_id"],
        "file_ids": files,
        "purpose": "paper",
        "idempotency_key": "paper",
    }
    batch = call(first, auth, "start_intake", **start)
    process(app)
    device = second_device(app_env, "student1")
    other = token(device)
    assert call(device, other, "start_intake", **start) == batch
    (job,) = OBJECTS.validate_python(call(device, other, "list_jobs")["items"])
    assert job["job_id"] == batch["job_id"]
    ref = {"job_id": job["job_id"]}
    peer = clients["student2"]
    assert call(peer, token(peer), "get_job", **ref)["status"] == 404
    (item,) = OBJECTS.validate_python(call(device, other, "get_job", **ref)["items"])
    data = OBJECT.validate_python(item["data"])
    assert data["missing"] == ["contribution"]
    assert (
        OBJECT.validate_python(data["form"])["doi"]
        == "10.1234/innograd.synthetic.2026.001"
    )
    answer = dict(
        **ref,
        key=item["key"],
        expected_version=job["version"],
        answer={"contribution": "我负责设计实验和整理数据。"},
        idempotency_key="contribution",
    )
    queued = call(device, other, "resolve_item", **answer)
    process(app)
    assert call(first, auth, "resolve_item", **answer) == queued
    (ready,) = OBJECTS.validate_python(call(device, other, "get_job", **ref)["items"])
    saved = OBJECT.validate_python(ready["data"])
    assert saved["submission_id"] == data["submission_id"]
    assert saved["missing"] == []
    draft = {"submission_id": saved["submission_id"]}
    assert call(peer, token(peer), "get_submission", **draft)["status"] == 404
    submit = dict(
        **draft, expected_lock_version=saved["lock_version"], idempotency_key="review"
    )
    confirm = call(device, other, "submit_for_review", **submit)
    assert confirm["status"] == "confirmation_required"
    assert call(first, auth, "get_submission", **draft)["versions"] == []
    endpoint = f"/api/v1/mcp/confirmations/{confirm['confirmation_id']}"
    approval = {"decision": "approve"}
    assert clients["student2"].post(endpoint, json=approval).status_code == 404
    receipt = device.post(endpoint, json=approval).raise_for_status()
    assert OBJECT.validate_json(receipt.content)["status"] == "approved"
    assert call(first, auth, "submit_for_review", **submit) == confirm
    assert first.post(endpoint, json=approval).content == receipt.content
    (version,) = OBJECTS.validate_python(
        call(first, auth, "get_submission", **draft)["versions"]
    )
    assert version["id"]
    assert (
        len(OBJECTS.validate_python(call(device, other, "list_submissions")["items"]))
        == 1
    )
