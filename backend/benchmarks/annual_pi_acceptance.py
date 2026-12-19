"""对本机原生 Pi 执行年度报告补证正反对照。

从 backend 运行 python -m benchmarks.annual_pi_acceptance <记录.json>。
"""

import argparse
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Client, Response
from pypdf import PdfReader

RULE = "submission_date_recorded"
STUDENT_NOTE = "本次申报对应通知书第 2 页，请核对该页。"
SUBMITTED = "Submission date: 2026-10-04."
ACCEPTED = "Acceptance date: 2026-10-04."
FIRST_PAGE = "Acceptance date: 2026-10-04. Submission date: not recorded."
AUTHOR = "Author: Lin Sample."
FORM = {
    "summary": (
        "本人 Lin Sample 本年度已投稿一篇题为 River Study 的论文。附件是两条同标题、同作者的独立投稿记录合订件，"
        "本次年度报告申报其中一条，表单尚未注明是哪条稿件编号。请核验实际投稿日期。"
    )
}


def notice_pdf(second_page: str) -> bytes:
    """用 PDF 内置 Helvetica 字体生成两个有独立正文流的页面。"""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for number, lines in enumerate(
        [
            [
                "Synthetic Research Notice - Manuscript ID: SYN-RIVER-014.",
                "Manuscript title: River Study.",
                AUTHOR,
                FIRST_PAGE,
            ],
            [
                "Synthetic Research Notice - Manuscript ID: SYN-RIVER-029.",
                "Manuscript title: River Study.",
                AUTHOR,
                second_page,
            ],
        ]
    ):
        stream_id = 5 + 2 * number
        page = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 792 612] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {stream_id} 0 R >>"
        )
        content = (
            "BT /F1 12 Tf 40 550 Td 20 TL "
            + " T* ".join(f"({line}) Tj" for line in lines)
            + " ET"
        ).encode("ascii")
        objects.extend(
            [
                page.encode("ascii"),
                f"<< /Length {len(content)} >>\nstream\n".encode()
                + content
                + b"\nendstream",
            ]
        )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, value in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode() + value + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(pdf)


def _body(response: Response, status: int) -> Any:
    assert response.status_code == status, (
        response.request.url.path,
        response.status_code,
        response.text,
    )
    return response.json()


def _post(
    client: Client, path: str, body: dict[str, Any], status: int
) -> dict[str, Any]:
    return _body(
        client.post(path, json=body, headers={"Idempotency-Key": str(uuid4())}), status
    )


def _record_job(
    app: FastAPI, job_id: str, version_id: str, file_id: str, source_pages: list[str]
) -> dict[str, Any]:
    from app.db import AIJob

    with app.state.sessions() as session:
        job: Any = session.get(AIJob, job_id)
        assert job.version_id == job.input_pack["version_id"] == version_id
        assert job.input_pack["snapshot"]["file_ids"] == [file_id]
        result: dict[str, Any] = job.result or {}
        record: dict[str, Any] = {
            "job_id": job.id,
            "version_id": version_id,
            "mode": job.config["mode"],
            "worker_status": job.status,
            "worker_error": job.error,
            "clarifications": cast(dict[str, Any], job.input_pack).get(
                "clarifications", []
            ),
            "checks": result.get("checks", []),
        }
        checks: list[dict[str, Any]] = record["checks"]
        for check in checks:
            for evidence in check["evidence"]:
                assert evidence["file_id"] == file_id
                text: str = evidence["quote"]
                quote = "".join(text.split())
                number = evidence["page_number"]
                assert isinstance(number, int) and 1 <= number <= len(source_pages)
                page = "".join(source_pages[number - 1].split())
                assert quote and quote in page, evidence
        return record


def _run_case(
    app: FastAPI,
    clients: dict[str, Client],
    user_ids: dict[str, str],
    name: str,
    second_page: str,
    record: dict[str, Any],
) -> None:
    from app import worker

    run_ai = cast(Callable[[object, Path], bool], worker.run_ai)
    drain = cast(Callable[[object], object], worker.drain)

    student, teacher, manager = (
        clients[role] for role in ("student1", "teacher", "manager")
    )
    teacher_queue = teacher.get("/api/v1/review-queue").json()
    manager_queue = manager.get("/api/v1/review-queue").json()
    raw_pdf = notice_pdf(second_page)
    source_pages = [page.extract_text() for page in PdfReader(BytesIO(raw_pdf)).pages]
    assert (
        len(source_pages) == 2
        and FIRST_PAGE in source_pages[0]
        and second_page in source_pages[1]
    )
    task = _post(
        manager,
        "/api/v1/cultivation-tasks",
        {
            "title": f"合成投稿凭证核验（{name}）",
            "period": "2026 年度",
            "deadline": (datetime.now(UTC) + timedelta(days=7)).isoformat(),
            "reviewer_id": user_ids["teacher"],
            "student_ids": [user_ids["student1"]],
        },
        201,
    )
    submission = _post(
        student, "/api/v1/submissions", {"kind": "annual", "task_id": task["id"]}, 201
    )
    path = f"/api/v1/submissions/{submission['id']}"
    uploaded = _body(
        student.post(
            path + "/files", files={"file": ("通知书.pdf", raw_pdf, "application/pdf")}
        ),
        201,
    )
    file_id = uploaded["id"]
    _body(
        student.patch(
            path + "/draft",
            json={"expected_lock_version": 0, "form": FORM, "file_ids": [file_id]},
        ),
        200,
    )
    submitted = _post(student, path + "/submit", {"expected_lock_version": 1}, 202)
    version_id = submitted["version_id"]
    record.update(
        submission_id=submission["id"],
        version_number=submitted["number"],
        version_id=version_id,
        file_id=file_id,
        source_pages=source_pages,
    )
    assert run_ai(app.state.sessions, app.state.file_root)
    detail = _body(student.get(path), 200)
    initial = record["initial"] = _record_job(
        app, submitted["ai_job_id"], version_id, file_id, source_pages
    )
    initial["review"] = detail["annual_review"]
    assert initial["mode"] == "pi" and initial["worker_status"] == "succeeded", initial
    assert initial["review"]["state"] == "needs_evidence", initial
    assert RULE in {issue["rule_id"] for issue in initial["review"]["issues"]}, initial
    assert _body(teacher.get("/api/v1/review-queue"), 200) == teacher_queue
    assert _body(manager.get("/api/v1/review-queue"), 200) == manager_queue

    supplement = _post(
        student,
        path + "/annual-review/supplement",
        {
            "version_id": version_id,
            "expected_lock_version": detail["lock_version"],
            "issue_id": RULE,
            "note": STUDENT_NOTE,
            "file_id": file_id,
            "page_number": 2,
        },
        202,
    )
    assert run_ai(app.state.sessions, app.state.file_root)
    drain(app.state.sessions)
    final = record["supplemented"] = _record_job(
        app, supplement["id"], version_id, file_id, source_pages
    )
    detail = _body(student.get(path), 200)
    final["review"] = detail["annual_review"]
    assert final["worker_status"] == "succeeded", final
    assert final["clarifications"] == [
        {
            "rule_id": RULE,
            "statement": STUDENT_NOTE,
            "file_id": file_id,
            "page_number": 2,
        }
    ]
    (check,) = [item for item in final["checks"] if item["rule_id"] == RULE]
    assert any(
        item.get("source_id")
        and item["page_number"] == 2
        and second_page in item["quote"]
        for item in check["evidence"]
    ), check
    assert detail["current_version_id"] == version_id
    assert _body(teacher.get("/api/v1/review-queue"), 200) == teacher_queue
    assert _body(manager.get("/api/v1/review-queue"), 200) == manager_queue
    if second_page == SUBMITTED:
        assert check["conclusion"] == "compliant", check
        assert all(issue["rule_id"] != RULE for issue in final["review"]["issues"]), (
            final
        )
        assert (
            final["review"]["state"] == "archived"
            and detail["effective_archive"]["version_id"] == version_id
        )
        assert student.get(f"/api/v1/files/{file_id}/download").content == raw_pdf
        final["archive_matches_uploaded_pdf"] = True
    else:
        assert check["conclusion"] == "unable_to_determine", check
        assert (
            final["review"]["state"] == "needs_evidence"
            and detail["effective_archive"] is None
        )
        (issue,) = [
            item for item in final["review"]["issues"] if item["rule_id"] == RULE
        ]
        assert (
            issue["state"] == "needs_evidence" and issue["student_note"] == STUDENT_NOTE
        )
    final["teacher_and_manager_queues_unchanged"] = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("请指定一个新的验收记录路径")
    with TemporaryDirectory(prefix="annual-pi-") as directory:
        root = Path(directory)
        os.environ.update(
            {
                "DATABASE_URL": f"sqlite:///{root / 'acceptance.db'}",
                "FILE_ROOT": str(root / "files"),
                "AI_MODE": "pi",
                "REVIEW_WORKFLOW": "agent",
            }
        )

        from app import seed
        from app.db import Base
        from app.main import app

        seed_users = cast(Callable[[object], dict[str, str]], seed.seed)

        Base.metadata.create_all(app.state.engine)
        clients: dict[str, Client] = {}
        user_ids: dict[str, str] = {}
        for username, password in seed_users(app.state.sessions).items():
            client = cast(Client, TestClient(app))
            login = _body(
                client.post(
                    "/api/v1/auth/login",
                    json={"username": username, "password": password},
                ),
                200,
            )
            client.headers["X-CSRF-Token"] = login["csrf_token"]
            clients[username], user_ids[username] = client, login["user"]["id"]
        report: dict[str, Any] = {
            "utc": datetime.now(UTC).isoformat(),
            "student_note": STUDENT_NOTE,
            "cases": {},
        }
        for name, second_page in (
            ("supports", SUBMITTED),
            ("does_not_support", ACCEPTED),
        ):
            case: dict[str, Any] = {}
            report["cases"][name] = case
            try:
                _run_case(app, clients, user_ids, name, second_page, case)
            except (AssertionError, KeyError, ValueError) as exc:
                case["error"] = str(exc) or type(exc).__name__
                print(f"{name}: 未通过", flush=True)
            else:
                print(f"{name}: 通过", flush=True)
            args.report.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            )
        app.state.engine.dispose()
    return int(any("error" in item for item in report["cases"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
