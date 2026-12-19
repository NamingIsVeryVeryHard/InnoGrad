from pathlib import Path
from typing import cast
from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from sqlalchemy.orm import Session, sessionmaker
from test_attachment_analysis import (
    AppEnv,
    ReviewWorker,
    submit_paper,
    upload_document,
)

from app import worker
from app.db import AttachmentAnalysis, File
from app.seed_scenarios import docx_bytes
from app.submissions.attachment_analysis import run_analysis


@pytest.mark.parametrize("tampered", [False, True], ids=["original", "replaced"])
def test_review_reuses_only_verified_docx_evidence(
    app_env: AppEnv, tampered: bool
) -> None:
    app, clients, _ = app_env
    owner = clients["student1"]
    sessions: sessionmaker[Session] = app.state.sessions
    root = Path(app.state.file_root)
    document = docx_bytes("题目：原件标题", {"正文": "仅在原件中的段落"})
    url, file_id = upload_document(app_env, "论文.docx", document)
    with patch(
        "app.materials.parsing.ET.fromstring", wraps=ElementTree.fromstring
    ) as parse:
        assert run_analysis(sessions, root)
        parse.assert_called_once()
        adopted_title = "手动填写的论文题目"
        with sessions.begin() as session:
            row = session.get(AttachmentAnalysis, file_id)
            assert row is not None and row.status == "ready"
            title = next(item for item in row.candidates if item["field"] == "title")
            assert title["value"] == "原件标题"
            row.candidates = [{**title, "value": adopted_title, "quote": "伪造引文"}]
            attachment = session.get(File, file_id)
            assert attachment is not None
            path = root / attachment.storage_key

        _, job_id = submit_paper(owner, url, file_id)
        snapshot = owner.get(url).json()["versions"][0]["snapshot"]
        assert snapshot["form"]["title"] == adopted_title
        if tampered:
            path.write_bytes(docx_bytes("题目：替换标题", {}))
        review_worker = cast(ReviewWorker, worker)
        assert review_worker.run_ai(sessions, root)
        parse.assert_called_once()

    job = owner.get(f"/api/v1/ai-jobs/{job_id}").json()
    assert job["status"] == "succeeded"
    result = job["result"]
    if tampered:
        assert result["blocks"] == []
        assert result["limitations"]
        return

    assert result["limitations"] == []
    assert result["blocks"] == [
        {
            "file_id": file_id,
            "text": text,
            "paragraph_id": f"p-{index}",
            "page_number": None,
        }
        for index, text in enumerate(
            [
                "题目：原件标题",
                "模拟数据 · 仅用于 InnoGrad 功能演示，不对应真实学生或真实成果。",
                "正文：仅在原件中的段落",
            ],
            1,
        )
    ]
