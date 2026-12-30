"""Isolated intake tests with the real cookie and personal Bearer authenticators."""

import hashlib
import secrets
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx import Client
from openpyxl import Workbook
from pydantic import TypeAdapter
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import (
    AttachmentAnalysis,
    Audit,
    Base,
    File,
    LoginSession,
    Submission,
    Supervision,
    User,
    Version,
)
from app.intake import jobs
from app.intake.batches import (
    IntakeContext,
    IntakeDownload,
    IntakeFile,
    IntakeJob,
    IntakeReceipt,
    instant,
)
from app.intake.batches_parsing import Original, parse_original
from app.intake.contracts import Material, Outcome, Processor, Resolver
from app.mcp.auth import McpPersonalToken
from app.mcp.contracts import Context

BASE_URL = "http://testserver"
DATA = "学号,姓名\n0001,李同学\n".encode()
FILES = {"file": ("roster.csv", DATA, "text/csv")}
TOOLS = {tool.name: tool for tool in jobs.TOOLS}
OBJECT = TypeAdapter(dict[str, object])
ROWS = TypeAdapter(list[dict[str, object]])


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _expires() -> str:
    return (datetime.now(UTC) + timedelta(hours=1)).isoformat()


def _process(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
    assert isinstance(ctx, IntakeContext)
    assert preview == (ctx.purpose == "preview")
    return [
        Outcome(m.file_id, "done", m.name, {"file_id": m.file_id}) for m in materials
    ]


def _resolve(ctx: Context, old: Outcome, answer: dict[str, object]) -> Outcome:
    assert old.status == "needs_input"
    assert ctx.user.enabled
    return Outcome(old.key, "done", "已补充", {**old.data, **answer})


@dataclass
class Intake:
    factory: sessionmaker[Session]
    root: Path
    app: FastAPI

    def call(
        self, name: str, *, actor: str = "alice", **arguments: object
    ) -> dict[str, object]:
        with self.factory.begin() as session:
            user = session.get_one(User, actor)
            ctx = Context(session, user, self.root, BASE_URL)
            result = TOOLS[name].execute(ctx, arguments)
            return OBJECT.validate_python(result)

    def host(self) -> Client:
        return TestClient(self.app)

    def client(self, actor: str = "alice") -> Client:
        client = self.host()
        client.cookies.set("session", actor)
        client.headers["X-CSRF-Token"] = f"csrf-{actor}"
        return client

    def bearer(self, actor: str = "alice", scope: str = "read write") -> str:
        token = "mcp_" + secrets.token_urlsafe(32)
        with self.factory.begin() as session:
            user = session.get_one(User, actor)
            session.add(
                McpPersonalToken(
                    id=str(uuid4()),
                    token_hash=_sha(token.encode()),
                    login_hash=_sha(actor.encode()),
                    client_id="pi",
                    resource=f"{BASE_URL}/mcp",
                    user_role=user.role,
                    scope=scope,
                    expires_at=_expires(),
                )
            )
        return f"Bearer {token}"

    def upload(
        self,
        upload_id: object,
        *,
        actor: str = "alice",
        name: str = "roster.csv",
        data: bytes = DATA,
        mime: str = "text/csv",
    ) -> str:
        response = self.client(actor).post(
            f"/api/v1/intake/{upload_id}/files", files={"file": (name, data, mime)}
        )
        assert response.status_code == 201, response.text
        return str(OBJECT.validate_json(response.content)["file_id"])

    def path(self, file_id: str) -> Path:
        with self.factory() as session:
            return self.root / session.get_one(IntakeFile, file_id).storage_key

    def start(self, actor: str = "alice", purpose: str = "auto") -> tuple[str, str]:
        upload_id = self.call("prepare_upload", actor=actor)["upload_id"]
        file_id = self.upload(upload_id, actor=actor)
        job = self.call(
            "start_intake",
            actor=actor,
            upload_id=upload_id,
            file_ids=[file_id],
            purpose=purpose,
        )
        return str(job["job_id"]), file_id

    def run(self, process: Processor = _process, resolve: Resolver = _resolve) -> bool:
        return jobs.run_one(self.factory, self.root, process, resolve)


@pytest.fixture
def intake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Intake]:
    for key in ("ISSUER", "AUDIENCE", "JWKS_URL", "CLIENT_IDS"):
        monkeypatch.delenv(f"MCP_OAUTH_{key}", raising=False)
    monkeypatch.delenv("MCP_PUBLIC_BASE_URL", raising=False)
    engine = create_engine(f"sqlite:///{tmp_path / 'intake.db'}")
    factory = sessionmaker(engine)
    root = tmp_path / "files"
    root.mkdir()
    app = FastAPI()
    app.state.sessions = factory
    app.state.file_root = root
    app.include_router(jobs.router)
    Base.metadata.create_all(engine)
    with factory.begin() as session:
        for actor, role in (
            ("alice", "student"),
            ("bob", "student"),
            ("manager", "manager"),
            ("colleague", "manager"),
            ("teacher", "teacher"),
            ("operator", "operator"),
        ):
            session.add(
                User(
                    id=actor,
                    username=actor,
                    name=actor,
                    role=role,
                    password_hash="unused",
                )
            )
            session.add(
                LoginSession(
                    token_hash=_sha(actor.encode()),
                    user_id=actor,
                    csrf=f"csrf-{actor}",
                    last_activity_at=instant(),
                    expires_at=_expires(),
                )
            )
    try:
        yield Intake(factory, root, app)
    finally:
        engine.dispose()


def test_host_upload_requires_matching_write_bearer_without_cookie_fallback(
    intake: Intake,
) -> None:
    prepared = intake.call("prepare_upload")
    target = str(prepared["file_upload_url"])
    assert target == f"{BASE_URL}/api/v1/intake/{prepared['upload_id']}/files"
    browser = intake.client()
    for invalid in ("", "Basic ignored", "Bearer invalid", "Bearer turn_expired"):
        assert (
            browser.post(
                target, files=FILES, headers={"Authorization": invalid}
            ).status_code
            == 401
        )
    readonly = intake.bearer(scope="read")
    assert (
        browser.post(
            target, files=FILES, headers={"Authorization": readonly}
        ).status_code
        == 403
    )
    other = intake.bearer("bob")
    assert (
        browser.post(target, files=FILES, headers={"Authorization": other}).status_code
        == 404
    )
    assert not list(intake.root.iterdir())
    host = intake.host()
    response = host.post(
        target, files=FILES, headers={"Authorization": intake.bearer()}
    )
    assert response.status_code == 201
    meta = OBJECT.validate_json(response.content)
    assert meta["size"] == len(DATA)
    assert meta["sha256"] == _sha(DATA)
    assert "storage_key" not in meta
    assert intake.call("get_upload", upload_id=prepared["upload_id"])["files"] == [meta]
    assert browser.post(target, files=FILES).content == response.content
    assert len(list(intake.root.iterdir())) == 1


@pytest.mark.parametrize(
    "change,code", [("revoke", 401), ("scope", 403), ("user", 403), ("client", 403)]
)
def test_bearer_is_checked_again_after_receiving_body(
    intake: Intake, change: str, code: int
) -> None:
    target = str(intake.call("prepare_upload")["file_upload_url"])
    bearer = intake.bearer()
    boundary = "test-boundary"

    def body() -> Iterator[bytes]:
        yield (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="roster.csv"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode()
        with intake.factory.begin() as session:
            grant = session.scalars(select(McpPersonalToken)).one()
            if change == "revoke":
                session.delete(grant)
            elif change == "scope":
                grant.scope = "read"
            elif change == "user":
                grant.login_hash = _sha(b"bob")
            else:
                grant.client_id = "different-host"
        yield DATA + f"\r\n--{boundary}--\r\n".encode()

    response = intake.client().post(
        target,
        content=body(),
        headers={
            "Authorization": bearer,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    assert response.status_code == code
    assert not list(intake.root.iterdir())
    with intake.factory() as session:
        assert session.scalar(select(IntakeFile)) is None


def test_cookie_manifest_mime_and_size(
    intake: Intake, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = intake.call(
        "prepare_upload",
        files=[
            {
                "name": "roster.csv",
                "size": len(DATA),
                "sha256": _sha(DATA),
                "media_type": "text/csv",
            }
        ],
    )
    upload_id = prepared["upload_id"]
    target = str(prepared["file_upload_url"])
    browser = intake.client()
    assert intake.call("get_upload", upload_id=upload_id)["missing"] == ["roster.csv"]
    assert browser.get(str(prepared["upload_url"])).status_code == 200
    assert intake.client("bob").get(str(prepared["upload_url"])).status_code == 404
    assert intake.host().post(target, files=FILES).status_code == 401
    assert (
        browser.post(target, files=FILES, headers={"X-CSRF-Token": ""}).status_code
        == 403
    )
    assert (
        browser.post(target, files=FILES, data={"size": len(DATA) + 1}).status_code
        == 422
    )
    assert (
        browser.post(target, files=FILES, data={"sha256": "0" * 64}).status_code == 422
    )
    for name, data, mime in (
        ("roster.csv", DATA, "application/pdf"),
        ("roster.csv", b"\x00", "text/csv"),
        ("roster.csv", b"", "text/csv"),
        ("roster.pdf", DATA, "application/pdf"),
        ("other.csv", DATA, "text/csv"),
        ("roster.xlsx", DATA, "application/octet-stream"),
        ("roster.csv", DATA.replace(b"0001", b"0002"), "text/csv"),
    ):
        assert (
            browser.post(target, files={"file": (name, data, mime)}).status_code == 422
        )
    with monkeypatch.context() as patch:
        patch.setattr("app.intake.storage.MAX_FILE_SIZE", len(DATA) - 1)
        assert browser.post(target, files=FILES).status_code == 413
    assert not list(intake.root.iterdir())
    response = browser.post(
        target, files=FILES, data={"sha256": _sha(DATA).upper(), "size": str(len(DATA))}
    )
    assert response.status_code == 201
    assert intake.call("get_upload", upload_id=upload_id)["missing"] == []
    assert (
        intake.path(str(OBJECT.validate_json(response.content)["file_id"])).read_bytes()
        == DATA
    )


def test_frozen_selection_cross_session_evidence_and_download(intake: Intake) -> None:
    upload_id = intake.call("prepare_upload")["upload_id"]
    file_id = intake.upload(upload_id)
    other_upload = intake.call("prepare_upload")["upload_id"]
    other_file = intake.upload(other_upload)
    with pytest.raises(HTTPException, match="原件不存在"):
        intake.call("start_intake", upload_id=upload_id, file_ids=[other_file])
    with pytest.raises(HTTPException, match="管理老师"):
        intake.call(
            "start_intake",
            upload_id=upload_id,
            file_ids=[file_id],
            purpose="student_records",
        )
    first = intake.call("start_intake", upload_id=upload_id, file_ids=[file_id])
    assert first["status"] == "queued"
    assert intake.call("start_intake", upload_id=upload_id, file_ids=[file_id]) == first
    job_id = first["job_id"]
    intake.upload(upload_id, name="additional.csv")
    assert intake.run()
    assert not intake.run()
    job = intake.call("get_job", job_id=job_id)
    assert job["status"] == "done"
    assert job["file_ids"] == [file_id]
    assert job["processed_files"] == 1
    assert job["counts"] == {"done": 1}
    assert (
        ROWS.validate_python(intake.call("list_jobs")["items"])[0]["job_id"] == job_id
    )
    receipt_id = ROWS.validate_python(job["items"])[0]["receipt_id"]
    assert intake.call("get_receipt", receipt_id=receipt_id)["status"] == "done"
    analysis = intake.call("get_file_analysis", file_id=file_id, limit=1)
    assert analysis["next_offset"] == 1
    rows = ROWS.validate_python(
        intake.call("get_file_analysis", file_id=file_id, offset=1)["blocks"]
    )
    assert rows[0]["text"] == "0001,李同学"
    assert rows[0]["paragraph_id"] == "row:2"
    evidence_id = rows[0]["evidence_id"]
    assert intake.call("get_evidence", evidence_id=evidence_id)["blocks"] == rows
    assert not intake.call("list_jobs", actor="bob")["items"]
    for name, arguments in (
        ("get_upload", {"upload_id": upload_id}),
        ("get_job", {"job_id": job_id}),
        ("get_receipt", {"receipt_id": receipt_id}),
        ("get_file_analysis", {"file_id": file_id}),
        ("get_evidence", {"evidence_id": evidence_id}),
        ("request_file_download", {"file_id": file_id}),
        ("cancel_job", {"job_id": job_id}),
    ):
        with pytest.raises(HTTPException) as denied:
            intake.call(name, actor="bob", **arguments)
        assert denied.value.status_code == 404
    link = str(intake.call("request_file_download", file_id=file_id)["download_url"])
    assert intake.host().get(link).status_code == 401
    assert intake.client("bob").get(link).status_code == 404
    response = intake.client().get(link)
    assert response.content == DATA
    assert response.headers["Cache-Control"] == "no-store"
    assert "attachment" in response.headers["Content-Disposition"]
    with intake.factory.begin() as session:
        session.scalars(select(IntakeDownload)).one().expires_at = "2000-01-01"
    assert intake.client().get(link).status_code == 404


def test_partial_retry_and_resolution_keep_prior_receipts(intake: Intake) -> None:
    upload_id = intake.call("prepare_upload")["upload_id"]
    done = intake.upload(upload_id)
    missing = intake.upload(upload_id, name="missing.csv")
    failed = intake.upload(upload_id, name="failed.csv")
    broken = intake.upload(
        upload_id, name="broken.pdf", data=b"%PDF-1.4\nbad", mime="application/pdf"
    )
    created = intake.call(
        "start_intake", upload_id=upload_id, file_ids=[done, missing, failed, broken]
    )
    job_id = created["job_id"]
    invoked: list[list[str]] = []

    def process(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        invoked.append([m.file_id for m in materials])
        if len(invoked) == 1:
            return [
                Outcome("complete", "done", "已处理", {"file_id": done}),
                Outcome(
                    "missing",
                    "needs_input",
                    "请补充贡献",
                    {"file_id": missing, "missing": ["contribution"]},
                ),
                Outcome("failed", "failed", "稍后重试", {"file_id": failed}),
            ]
        return [Outcome("failed", "done", "已恢复", {"file_id": failed})]

    assert intake.run(process)
    job = intake.call("get_job", job_id=job_id)
    assert job["status"] == "needs_input"
    assert job["counts"] == {"failed": 2, "done": 1, "needs_input": 1}
    assert intake.call("get_file_analysis", file_id=broken)["status"] == "failed"
    filtered = intake.call("list_job_items", job_id=job_id, status="needs_input")
    question = ROWS.validate_python(filtered["items"])[0]
    answer = {"contribution": "数据分析"}

    def resolve(version: object) -> dict[str, object]:
        return intake.call(
            "resolve_item",
            job_id=job_id,
            key=question["key"],
            answer=answer,
            expected_version=version,
        )

    with pytest.raises(HTTPException) as stale:
        resolve(created["version"])
    assert stale.value.status_code == 409
    result = resolve(job["version"])
    assert result["status"] == "queued"
    with pytest.raises(HTTPException):
        resolve(job["version"])
    assert intake.run(process)
    assert intake.call("get_job", job_id=job_id)["status"] == "partial"
    assert intake.call("get_job", job_id=job_id)["processed_files"] == 4
    receipts = ROWS.validate_python(
        intake.call("get_receipt", job_id=job_id, key="missing")["items"]
    )
    assert [row["status"] for row in receipts] == ["done", "needs_input"]
    assert receipts[0]["answer"] == answer
    assert receipts[1]["receipt_id"] == question["receipt_id"]
    with pytest.raises(HTTPException):
        intake.call("retry_items", job_id=job_id, keys=["complete"])
    intake.call("retry_items", job_id=job_id, keys=["failed"])
    assert intake.run(process)
    assert intake.call("get_job", job_id=job_id)["counts"] == {"done": 3, "failed": 1}
    intake.call("retry_items", job_id=job_id)
    assert intake.run(process)
    assert invoked == [[done, missing, failed], [failed]]
    failed_rows = intake.call("list_job_items", job_id=job_id, status="failed")
    failed_item = ROWS.validate_python(failed_rows["items"])[0]
    assert failed_item["file_ids"] == [broken]
    assert failed_item["attempts"] == 2


def test_preview_and_processing_errors_rollback_domain_writes(intake: Intake) -> None:
    def write(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
        ctx.session.add(
            Audit(
                action="test.write",
                actor_id=ctx.user.id,
                object_id=materials[0].file_id,
            )
        )
        ctx.session.flush()
        if not preview:
            raise RuntimeError("private backend detail")
        return _process(ctx, materials, preview)

    preview_id, _ = intake.start(purpose="preview")
    assert intake.run(write)
    assert intake.call("get_job", job_id=preview_id)["status"] == "done"
    job_id, _ = intake.start()
    assert intake.run(write)
    failed = intake.call("get_job", job_id=job_id)
    assert failed["status"] == "failed"
    assert "private backend detail" not in str(failed)
    with intake.factory() as session:
        assert session.scalar(select(Audit).where(Audit.action == "test.write")) is None
    intake.call("retry_items", job_id=job_id)
    assert intake.run()
    assert intake.call("get_job", job_id=job_id)["counts"] == {"done": 1}
    assert (
        len(ROWS.validate_python(intake.call("get_receipt", job_id=job_id)["items"]))
        == 2
    )


def test_parser_failure_tracks_attempt_without_logging_material(
    intake: Intake, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    job_id, file_id = intake.start()
    caplog.set_level("INFO", logger="app.intake.batches_worker")

    def broken(_root: Path, _original: Original) -> Material:
        raise TypeError("private document text")

    monkeypatch.setattr("app.intake.batches_worker.parse_original", broken)
    assert intake.run()
    assert intake.call("get_job", job_id=job_id)["status"] == "failed"
    assert f"job_id={job_id} attempt=1 outcome=failed" in caplog.text
    assert file_id in caplog.text and "TypeError" in caplog.text
    assert "private document text" not in caplog.text


def test_worker_reclaims_expired_lease_without_committing_late_results(
    intake: Intake,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job_id, _ = intake.start()
    caplog.set_level("INFO", logger="app.intake.batches_worker")
    runs: list[str] = []

    def process(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        runs.append(ctx.user.id)
        return _process(ctx, materials, preview)

    def interrupted(root: Path, original: Original) -> Material:
        assert intake.call("get_job", job_id=job_id)["status"] == "running"
        assert not intake.run(process)
        with intake.factory.begin() as session:
            job = session.get_one(IntakeJob, job_id)
            assert job.execution_token
            job.lease_until = "2000-01-01"
        monkeypatch.setattr("app.intake.batches_worker.parse_original", parse_original)
        assert intake.run(process)
        return parse_original(root, original)

    monkeypatch.setattr("app.intake.batches_worker.parse_original", interrupted)
    assert intake.run(process)
    assert runs == ["alice"]
    assert f"job_id={job_id} attempt=1 outcome=claim_lost" in caplog.text
    assert f"job_id={job_id} attempt=2 outcome=done" in caplog.text
    assert intake.call("get_job", job_id=job_id)["status"] == "done"
    with intake.factory() as session:
        job = session.get_one(IntakeJob, job_id)
        assert job.execution_token is None and job.lease_until is None
        assert job.attempts == 2
        assert session.scalars(select(IntakeReceipt)).one().job_id == job_id


def test_expiry_inside_business_command_rolls_back_writes(intake: Intake) -> None:
    job_id, _ = intake.start()

    def late(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
        ctx.session.add(
            Audit(actor_id=ctx.user.id, action="test.late", object_id=job_id)
        )
        ctx.session.get_one(IntakeJob, job_id).lease_until = "2000-01-01"
        return _process(ctx, materials, preview)

    assert intake.run(late)
    with intake.factory.begin() as session:
        assert session.scalar(select(Audit).where(Audit.action == "test.late")) is None
        assert session.scalar(select(IntakeReceipt)) is None
        session.get_one(IntakeJob, job_id).lease_until = "2000-01-01"
    assert intake.run()
    assert intake.call("get_job", job_id=job_id)["status"] == "done"


@pytest.mark.parametrize("stop", ["cancel", "disabled", "scope"])
def test_cancel_or_revocation_while_parsing_prevents_processing(
    intake: Intake,
    monkeypatch: pytest.MonkeyPatch,
    stop: str,
) -> None:
    with intake.factory.begin() as session:
        session.add(
            Supervision(
                id="relation",
                student_id="alice",
                teacher_id="manager",
                valid_from=instant(),
            )
        )
    job_id, file_id = intake.start("manager", "student_records")
    url = str(
        intake.call("request_file_download", actor="manager", file_id=file_id)[
            "download_url"
        ]
    )

    def interrupt(root: Path, original: Original) -> Material:
        if stop == "cancel":
            cancelled = intake.call("cancel_job", job_id=job_id, actor="manager")
            assert cancelled["status"] == "cancelled"
        else:
            with intake.factory.begin() as session:
                if stop == "scope":
                    session.get_one(Supervision, "relation").valid_to = instant()
                else:
                    session.get_one(User, "manager").enabled = 0
        return parse_original(root, original)

    def unexpected(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        pytest.fail("A cancelled or revoked task reached the business processor")

    monkeypatch.setattr("app.intake.batches_worker.parse_original", interrupt)
    assert intake.run(unexpected)
    with intake.factory() as session:
        assert session.get_one(IntakeJob, job_id).status == "cancelled"
        assert session.scalar(select(IntakeReceipt)) is None
    assert not intake.run()
    if stop != "cancel":
        assert intake.client("manager").get(url).status_code in (401, 404)
        with pytest.raises(HTTPException):
            intake.call("get_job", actor="manager", job_id=job_id)
        with pytest.raises(HTTPException):
            intake.call("get_file_analysis", actor="manager", file_id=file_id)


@pytest.mark.parametrize("corrupt", ["hash", "size", "symlink"])
def test_integrity_is_rechecked_on_worker_and_download(
    intake: Intake, corrupt: str
) -> None:
    job_id, file_id = intake.start()
    link = str(intake.call("request_file_download", file_id=file_id)["download_url"])
    path = intake.path(file_id)
    path.unlink()
    if corrupt == "symlink":
        target = path.parent.parent / "outside"
        target.write_bytes(DATA)
        path.symlink_to(target)
    else:
        path.write_bytes(DATA[:-1] if corrupt == "size" else b"x" * len(DATA))
    assert intake.client().get(link).status_code == 404
    assert intake.run()
    assert intake.call("get_job", job_id=job_id)["status"] == "failed"
    path.unlink()
    path.write_bytes(DATA)
    intake.call("retry_items", job_id=job_id)
    assert intake.run()
    assert intake.call("get_job", job_id=job_id)["status"] == "done"


def test_historical_file_requires_frozen_reference_and_live_scope(
    intake: Intake,
) -> None:
    key = str(uuid4())
    (intake.root / key).write_bytes(DATA)
    with intake.factory.begin() as session:
        session.add_all(
            [
                Supervision(
                    id="relation",
                    student_id="alice",
                    teacher_id="teacher",
                    valid_from=instant(),
                ),
                Submission(
                    id="sub", student_id="alice", kind="paper", reviewer_id="teacher"
                ),
                File(
                    id="legacy",
                    owner_id="alice",
                    submission_id="sub",
                    name="file.csv",
                    storage_key=key,
                    media_type="text/csv",
                    sha256=_sha(DATA),
                    size=len(DATA),
                ),
                AttachmentAnalysis(
                    file_id="legacy",
                    status="ready",
                    blocks=[
                        {
                            "file_id": "legacy",
                            "text": "0001",
                            "page_number": 1,
                            "paragraph_id": None,
                        }
                    ],
                ),
            ]
        )
    with pytest.raises(HTTPException):
        intake.call("request_file_download", actor="teacher", file_id="legacy")
    with intake.factory.begin() as session:
        session.add(
            Version(
                id="v", submission_id="sub", number=1, snapshot={"file_ids": ["legacy"]}
            )
        )
        session.get_one(Submission, "sub").current_version_id = "v"
    url = str(
        intake.call("request_file_download", actor="teacher", file_id="legacy")[
            "download_url"
        ]
    )
    assert intake.client("teacher").get(url).content == DATA
    assert (
        intake.call("get_evidence", actor="teacher", file_id="legacy", page_number=1)[
            "total"
        ]
        == 1
    )
    with intake.factory.begin() as session:
        session.get_one(Supervision, "relation").valid_to = instant()
    assert intake.client("teacher").get(url).status_code == 404
    with pytest.raises(HTTPException):
        intake.call("get_evidence", actor="teacher", file_id="legacy")


def test_workbook_analysis_preserves_sheet_and_leading_zeroes(intake: Intake) -> None:
    content = BytesIO()
    book = Workbook()
    sheet = book.create_sheet("学生")
    sheet.append(["学号", "姓名"])
    sheet.append(["0012", "李同学"])
    sheet.append([13, "赵同学"])
    sheet["A3"].number_format = "0000"
    book.save(content)
    book.close()
    upload_id = intake.call("prepare_upload")["upload_id"]
    file_id = intake.upload(
        upload_id,
        name="roster.xlsx",
        data=content.getvalue(),
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    intake.call(
        "start_intake", upload_id=upload_id, file_ids=[file_id], purpose="preview"
    )
    assert intake.run()
    evidence = intake.call("get_evidence", file_id=file_id, paragraph_id="学生!2")
    assert ROWS.validate_python(evidence["blocks"])[0]["text"] == "0012,李同学"
    formatted = intake.call("get_evidence", file_id=file_id, paragraph_id="学生!3")
    assert ROWS.validate_python(formatted["blocks"])[0]["text"] == "0013,赵同学"


def test_concurrent_duplicate_uploads_and_starts_share_one_original_and_job(
    intake: Intake,
) -> None:
    upload_id = intake.call("prepare_upload")["upload_id"]

    def start() -> tuple[str, str]:
        file_id = intake.upload(upload_id)
        job = intake.call("start_intake", upload_id=upload_id, file_ids=[file_id])
        return file_id, str(job["job_id"])

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.submit(start), workers.submit(start)
        assert first.result() == second.result()
    assert len(list(intake.root.iterdir())) == 1
    assert len(ROWS.validate_python(intake.call("list_jobs")["items"])) == 1
    assert intake.run()
    assert not intake.run()


def test_visible_submission_may_reference_a_student_original(intake: Intake) -> None:
    content = BytesIO()
    with ZipFile(content, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>证明正文</w:t></w:r></w:p></w:body></w:document>",
        )
    upload_id = intake.call("prepare_upload")["upload_id"]
    file_id = intake.upload(
        upload_id,
        name="proof.docx",
        data=content.getvalue(),
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    intake.call("start_intake", upload_id=upload_id, file_ids=[file_id])
    assert intake.run()
    with intake.factory.begin() as session:
        original = session.get_one(IntakeFile, file_id)
        session.add_all(
            [
                Supervision(
                    id="s",
                    student_id="alice",
                    teacher_id="teacher",
                    valid_from=instant(),
                ),
                Submission(
                    id="sub", student_id="alice", kind="paper", reviewer_id="teacher"
                ),
                File(
                    id="attached",
                    owner_id="alice",
                    submission_id="sub",
                    name=original.name,
                    storage_key=original.storage_key,
                    media_type=original.media_type,
                    sha256=original.sha256,
                    size=original.size,
                ),
            ]
        )
    with pytest.raises(HTTPException):
        intake.call("get_evidence", actor="teacher", file_id=file_id)
    with intake.factory.begin() as session:
        session.add(
            Version(
                id="v",
                submission_id="sub",
                number=1,
                snapshot={"file_ids": ["attached"]},
            )
        )
        session.get_one(Submission, "sub").current_version_id = "v"
    evidence = intake.call("get_evidence", actor="teacher", file_id=file_id)
    assert ROWS.validate_python(evidence["blocks"])[0]["text"] == "证明正文"
    url = str(
        intake.call("request_file_download", actor="teacher", file_id=file_id)[
            "download_url"
        ]
    )
    assert intake.client("teacher").get(url).content == content.getvalue()
    with intake.factory.begin() as session:
        session.get_one(Supervision, "s").valid_to = instant()
    assert intake.client("teacher").get(url).status_code == 404


def test_revoking_scope_created_by_processing_hides_result_and_receipt(
    intake: Intake,
) -> None:
    job_id, file_id = intake.start("manager", "student_records")

    def process(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        ctx.session.add(
            Supervision(
                id="new",
                teacher_id=ctx.user.id,
                student_id="alice",
                valid_from=instant(),
            )
        )
        return _process(ctx, materials, preview)

    assert intake.run(process)
    job = intake.call("get_job", actor="manager", job_id=job_id)
    assert job["status"] == "done"
    receipt_id = ROWS.validate_python(job["items"])[0]["receipt_id"]
    with intake.factory.begin() as session:
        session.get_one(Supervision, "new").valid_to = instant()
    assert intake.call("list_jobs", actor="manager")["items"] == []
    with pytest.raises(HTTPException):
        intake.call("get_receipt", actor="manager", receipt_id=receipt_id)
    with pytest.raises(HTTPException):
        intake.call("request_file_download", actor="manager", file_id=file_id)


def _waiting_batch(
    intake: Intake,
    *cases: str,
    actor: str = "manager",
    purpose: str = "auto",
    with_failure: bool = False,
) -> tuple[str, int]:
    def pending(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        items = [
            Outcome(
                f"proof-{case}",
                "needs_input",
                "待确定归属",
                {
                    "case_id": case,
                    "file_id": materials[0].file_id,
                },
            )
            for case in cases
        ]
        if with_failure:
            items.append(Outcome("unrelated", "failed", "其他材料处理失败"))
        return items

    job_id, _ = intake.start(actor, purpose)
    assert intake.run(pending)
    job = intake.call("get_job", actor=actor, job_id=job_id)
    assert job["status"] == "needs_input"
    version = job["version"]
    assert isinstance(version, int)
    return job_id, version


def _matched_roster(
    ctx: Context, materials: list[Material], preview: bool
) -> list[Outcome]:
    return [
        Outcome(
            "row-1",
            "done",
            "已匹配",
            {
                "student_number": "0012",
                "resolved_case_ids": ["a", "a", "b", "c"],
            },
        ),
        Outcome(
            "row-2",
            "done",
            "已匹配",
            {
                "student_number": "0013",
                "resolved_case_ids": ["d"],
            },
        ),
    ]


def test_roster_groups_case_receipts_by_prior_job_and_recomputes_status(
    intake: Intake,
) -> None:
    partial, v1 = _waiting_batch(intake, "a", "d", with_failure=True)
    waiting, v2 = _waiting_batch(intake, "b", "unknown")
    done, v3 = _waiting_batch(intake, "c")
    source, _ = intake.start("manager", "student_records")
    assert intake.run(_matched_roster)
    new_items = ROWS.validate_python(
        intake.call("get_job", actor="manager", job_id=source)["items"]
    )
    source_receipts = {row["key"]: row["receipt_id"] for row in new_items}
    for job_id, version, status in (
        (partial, v1, "partial"),
        (waiting, v2, "needs_input"),
        (done, v3, "done"),
    ):
        job = intake.call("get_job", actor="manager", job_id=job_id)
        assert job["version"] == version + 1
        assert job["status"] == status
    assert intake.call("get_job", actor="manager", job_id=partial)["counts"] == {
        "done": 2,
        "failed": 1,
    }
    for key, via, student in (
        ("proof-a", "row-1", "0012"),
        ("proof-d", "row-2", "0013"),
    ):
        history = ROWS.validate_python(
            intake.call("get_receipt", actor="manager", job_id=partial, key=key)[
                "items"
            ]
        )
        assert [row["status"] for row in history] == ["done", "needs_input"]
        assert history[0]["version"] == v1 + 1
        assert history[0]["file_ids"] == history[1]["file_ids"]
        assert history[0]["data"] == {
            **OBJECT.validate_python(history[1]["data"]),
            "student_number": student,
            "resolved_by_job_id": source,
            "resolved_by_receipt_id": source_receipts[via],
        }
    with pytest.raises(HTTPException) as stale:
        intake.call(
            "resolve_item",
            actor="manager",
            job_id=waiting,
            key="proof-unknown",
            expected_version=v2,
            answer={"student_number": "0007"},
        )
    assert stale.value.status_code == 409
    intake.start("manager", "student_records")
    assert intake.run(_matched_roster)
    replayed = intake.call("get_job", actor="manager", job_id=waiting)
    assert replayed["version"] == v2 + 1
    assert replayed["counts"] == {"done": 1, "needs_input": 1}


def test_roster_respects_owner_scope_cancellation_and_both_previews(
    intake: Intake,
) -> None:
    with intake.factory.begin() as session:
        session.add(
            Supervision(
                id="old", teacher_id="manager", student_id="alice", valid_from=instant()
            )
        )
    revoked, version = _waiting_batch(intake, "a")
    with intake.factory.begin() as session:
        session.get_one(Supervision, "old").valid_to = instant()
    foreign, other_version = _waiting_batch(intake, "a", actor="colleague")
    preview, preview_version = _waiting_batch(intake, "a", purpose="preview")
    cancelled, cancelled_version = _waiting_batch(intake, "a")
    intake.call("cancel_job", actor="manager", job_id=cancelled)
    eligible, current = _waiting_batch(intake, "a")
    intake.start("manager", "preview")
    assert intake.run(_matched_roster)
    assert (
        intake.call("get_job", actor="manager", job_id=eligible)["version"] == current
    )
    intake.start("manager", "student_records")
    assert intake.run(_matched_roster)
    assert intake.call("get_job", actor="manager", job_id=eligible)["status"] == "done"
    with intake.factory() as session:
        for job_id, expected, status in (
            (revoked, version, "needs_input"),
            (foreign, other_version, "needs_input"),
            (preview, preview_version, "needs_input"),
            (cancelled, cancelled_version + 1, "cancelled"),
        ):
            job = session.get_one(IntakeJob, job_id)
            assert (job.version, job.status) == (expected, status)
            receipts = session.scalars(
                select(IntakeReceipt).where(IntakeReceipt.job_id == job_id)
            )
            assert receipts.one().status == "needs_input"


def test_roster_preserves_concurrently_queued_manual_answer(
    intake: Intake,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, version = _waiting_batch(intake, "a")
    intake.start("manager", "student_records")

    def answer_during_parse(root: Path, original: Original) -> Material:
        intake.call(
            "resolve_item",
            actor="manager",
            job_id=old,
            key="proof-a",
            expected_version=version,
            answer={"student_number": "0099"},
        )
        return parse_original(root, original)

    with monkeypatch.context() as patch:
        patch.setattr("app.intake.batches_worker.parse_original", answer_during_parse)
        assert intake.run(_matched_roster)
    queued = intake.call("get_job", actor="manager", job_id=old)
    assert (queued["version"], queued["status"]) == (version + 1, "queued")
    assert intake.run()
    result = intake.call("get_job", actor="manager", job_id=old)
    item = ROWS.validate_python(result["items"])[0]
    assert OBJECT.validate_python(item["data"])["student_number"] == "0099"


def test_roster_lost_lease_rolls_back_previous_batch_updates(intake: Intake) -> None:
    old, version = _waiting_batch(intake, "a")
    new, _ = intake.start("manager", "student_records")

    def late(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
        ctx.session.get_one(IntakeJob, new).lease_until = "2000-01-01"
        return _matched_roster(ctx, materials, preview)

    assert intake.run(late)
    job = intake.call("get_job", actor="manager", job_id=old)
    assert (job["version"], job["status"]) == (version, "needs_input")
    with intake.factory() as session:
        assert session.scalars(select(IntakeReceipt)).one().job_id == old
        assert (
            session.scalar(select(Audit).where(Audit.action == "intake.case_resolved"))
            is None
        )
        session.get_one(IntakeJob, new).lease_until = "2000-01-01"
        session.commit()
    assert intake.run(_matched_roster)
    assert intake.call("get_job", actor="manager", job_id=old)["status"] == "done"


def test_roster_ignores_unconfirmed_matches_and_refreshes_scope(intake: Intake) -> None:
    old, version = _waiting_batch(intake, "a")

    def unconfirmed(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        return [
            Outcome("failed", "failed", "匹配失败", {"resolved_case_ids": ["a"]}),
            Outcome("pending", "needs_input", "仍待确认", {"resolved_case_ids": ["a"]}),
            Outcome("malformed", "done", "无有效引用", {"resolved_case_ids": "a"}),
        ]

    def establish(
        ctx: Context, materials: list[Material], preview: bool
    ) -> list[Outcome]:
        ctx.session.add(
            Supervision(
                id="new",
                teacher_id=ctx.user.id,
                student_id="alice",
                valid_from=instant(),
            )
        )
        return _matched_roster(ctx, materials, preview)

    intake.start("manager", "student_records")
    assert intake.run(unconfirmed)
    assert intake.call("get_job", actor="manager", job_id=old)["version"] == version
    intake.start("manager", "student_records")
    assert intake.run(establish)
    assert intake.call("get_job", actor="manager", job_id=old)["status"] == "done"
    with intake.factory.begin() as session:
        session.get_one(Supervision, "new").valid_to = instant()
    with pytest.raises(HTTPException):
        intake.call("get_receipt", actor="manager", job_id=old)
