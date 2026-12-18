import json
from pathlib import Path
from typing import Literal, Protocol, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import Client
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app import worker
from app.materials.parsing import AttachmentText
from app.seed_scenarios import docx_bytes
from app.submissions.attachment_analysis import run_analysis

AppEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]


class ReviewWorker(Protocol):
    def run_ai(self, factory: sessionmaker[Session], root: Path) -> bool: ...


class Candidate(BaseModel, strict=True):
    field: Literal["title", "journal", "doi", "authors", "author_order"]
    auto_fill: bool
    value: str
    quote: str
    page_number: int | None
    paragraph_id: str | None


class Analysis(BaseModel, strict=True):
    file_id: str
    status: Literal["queued", "running", "ready", "failed"]
    error: str | None
    suggested_kind: str | None = None
    candidates: list[Candidate]


def upload_paper(
    app_env: AppEnv, filename: str, data: bytes, *, use_agent: bool = False
) -> tuple[str, str]:
    _, clients, ids = app_env
    owner = clients["student1"]
    created = owner.post(
        "/api/v1/submissions",
        headers={"Idempotency-Key": str(uuid4())},
        json={"kind": "paper", "reviewer_id": ids["teacher"]},
    )
    assert created.status_code == 201, created.text
    url = f"/api/v1/submissions/{created.json()['id']}"
    uploaded = owner.post(
        url + "/files",
        params={"use_agent": use_agent},
        files={"file": (filename, data)},
    )
    assert uploaded.status_code == 201, uploaded.text
    return url, uploaded.json()["id"]


def read_analysis(owner: Client, file_id: str) -> Analysis:
    response = owner.get(f"/api/v1/files/{file_id}/analysis")
    assert response.status_code == 200, response.text
    analysis = Analysis.model_validate_json(response.content)
    assert analysis.file_id == file_id
    return analysis


def test_docx_analysis_with_evidence_is_private(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    owner = clients["student1"]
    document = docx_bytes(
        "题目：测试题目",
        {"作者": "学生二、演示学生一", "期刊": "测试期刊", "DOI": "10.1234/example"},
    )
    _, file_id = upload_paper(app_env, "论文.docx", document)
    queued = read_analysis(owner, file_id)
    assert queued.status == "queued"
    assert queued.error is None
    assert queued.candidates == []

    assert run_analysis(app.state.sessions, app.state.file_root) is True
    ready = read_analysis(owner, file_id)
    assert ready.status == "ready"
    assert ready.error is None
    assert ready.suggested_kind == "paper"
    expected = {
        "title": ("测试题目", "题目：测试题目", "p-1"),
        "authors": ("学生二、演示学生一", "作者：学生二、演示学生一", "p-3"),
        "author_order": ("2", "作者：学生二、演示学生一", "p-3"),
        "journal": ("测试期刊", "期刊：测试期刊", "p-4"),
        "doi": ("10.1234/example", "DOI：10.1234/example", "p-5"),
    }
    assert len(ready.candidates) == len(expected)
    assert {
        item.field: (item.value, item.quote, item.paragraph_id)
        for item in ready.candidates
    } == expected
    for item in ready.candidates:
        assert item.page_number is None
        assert item.auto_fill is (item.field != "author_order")

    for actor in ("student2", "teacher", "operator"):
        response = clients[actor].get(f"/api/v1/files/{file_id}/analysis")
        assert response.status_code == 404


def test_failed_pdf_analysis_allows_draft_and_submit(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    owner = clients["student1"]
    url, file_id = upload_paper(app_env, "broken.pdf", b"%PDF-1.7 truncated")
    assert run_analysis(app.state.sessions, app.state.file_root) is True
    failed = read_analysis(owner, file_id)
    assert failed.status == "failed"
    assert failed.error and failed.error.strip()
    assert failed.candidates == []

    submit_paper(owner, url, file_id)


def submit_paper(owner: Client, url: str, file_id: str) -> tuple[str, str]:
    draft = owner.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": {
                "title": "手动填写的论文题目",
                "contribution": "实验设计",
                "publication_status": "accepted",
                "acceptance_date": "2026-10-20",
            },
            "file_ids": [file_id],
        },
    )
    assert draft.status_code == 200, draft.text
    submitted = owner.post(
        url + "/submit",
        headers={"Idempotency-Key": str(uuid4())},
        json={"expected_lock_version": 1},
    )
    assert submitted.status_code == 202, submitted.text
    return submitted.json()["version_id"], submitted.json()["ai_job_id"]


def test_model_requires_verbatim_evidence_and_manual_confirmation(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = app_env
    document = docx_bytes("无标签标题", {"DOI": "invalid"})
    _, file_id = upload_paper(app_env, "论文.docx", document, use_agent=True)
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("AI_BASE_URL", "https://example.org")
    monkeypatch.setenv("AI_MODEL", "test")
    monkeypatch.setenv("AI_API_KEY", "test")
    suggestions = [
        {"field": "title", "value": "无标签标题", "quote": "无标签标题"},
        {"field": "journal", "value": "虚构期刊", "quote": "无标签标题"},
        {"field": "authors", "value": "虚构作者", "quote": "作者：虚构作者"},
    ]
    agent = Mock(return_value=json.dumps({"candidates": suggestions}))
    monkeypatch.setattr("app.submissions.attachment_analysis.run_agent", agent)
    assert run_analysis(app.state.sessions, app.state.file_root)
    agent.assert_called_once()
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert ready.suggested_kind is None
    assert ready.candidates == [
        Candidate(
            field="title",
            value="无标签标题",
            quote="无标签标题",
            page_number=None,
            paragraph_id="p-1",
            auto_fill=False,
        )
    ]


@pytest.mark.parametrize("late", [False, True])
def test_review_uses_frozen_submission_independently_of_draft_analysis(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    app, clients, _ = app_env
    owner = clients["student1"]
    url, file_id = upload_paper(app_env, "论文.docx", docx_bytes("题目：原件标题", {}))
    draft_block = AttachmentText(
        text="题目：草稿误读",
        page_number=1,
        paragraph_id=None,
        parser="ocr",
        ocr_confidence=0.6,
    )
    monkeypatch.setattr(
        "app.submissions.attachment_analysis.attachment_text",
        Mock(return_value=[draft_block]),
    )
    if not late:
        assert run_analysis(app.state.sessions, app.state.file_root)
    version_id, job_id = submit_paper(owner, url, file_id)
    job_url = f"/api/v1/ai-jobs/{job_id}"
    review_worker = cast(ReviewWorker, worker)
    assert review_worker.run_ai(app.state.sessions, app.state.file_root)
    job = owner.get(job_url).json()
    assert job["status"] == "succeeded"
    assert job["version_id"] == version_id
    assert job["result"]["blocks"][0] == {
        "file_id": file_id,
        "text": "题目：原件标题",
        "paragraph_id": "p-1",
        "page_number": None,
    }
    if late:
        assert read_analysis(owner, file_id).status == "queued"
        assert run_analysis(app.state.sessions, app.state.file_root)
        assert owner.get(job_url).json() == job
    snapshot = owner.get(url).json()["versions"][0]["snapshot"]
    assert snapshot["form"]["title"] == "手动填写的论文题目"
    (suggestion,) = read_analysis(owner, file_id).candidates
    assert suggestion.value == "草稿误读"
    assert suggestion.auto_fill is False


def test_ambiguous_labels_and_incomplete_authors_require_confirmation(
    app_env: AppEnv,
) -> None:
    app, clients, _ = app_env
    document = docx_bytes(
        "题目：第一标题", {"标题": "第二标题", "作者": "演示学生一等"}
    )
    _, file_id = upload_paper(app_env, "论文.docx", document)
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert {item.value for item in ready.candidates} == {
        "第一标题",
        "第二标题",
        "演示学生一等",
    }
    assert all(not item.auto_fill for item in ready.candidates)
