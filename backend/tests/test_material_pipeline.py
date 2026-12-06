from io import BytesIO
import json

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import select

from app.db import Supervision
from app.materials.pipeline import to_bundle
from app.materials.scoring import score_rules
from test_workflow import env as submission_env, paper, post  # noqa: F401


def test_practice_evidence_survives_missing_prerequisite():
    evidence = {"pageId": "report:1", "quote": "S001 完成了实践测试"}
    pages = [{"id": "report:1", "text": evidence["quote"], "quality": "accepted"}]
    facts = {
        "studentId": "S001",
        "identityEvidence": [evidence],
        "observations": [
            {
                "id": "test-proof",
                "metric": "practice_test",
                "eventId": "practice-1",
                "value": True,
                "date": "2026-01-20",
                "evidence": [evidence],
            }
        ],
    }
    result = score_rules(
        facts,
        {"student_id": "S001", "academic_year": 2025, "practice_id": "practice-1"},
        pages,
    )
    assert result["dimensions"]["D6"]["score"] is None
    assert result["dimensions"]["D6"]["factIds"] == ["test-proof"]
    assert "practice_dependency" in {issue["code"] for issue in result["issues"]}


def test_material_pipeline_score_and_bundle_contract():
    pages = [
        {
            "id": "doc-1:p1",
            "document_id": "doc-1",
            "number": 1,
            "text": "学号 S001；本学年完成了研究训练。",
            "method": "native",
            "quality": "accepted",
            "confidence": None,
        }
    ]
    facts = {
        "studentId": "S001",
        "identityEvidence": [{"pageId": "doc-1:p1", "quote": "学号 S001"}],
        "observations": [
            {
                "id": "training-1",
                "metric": "training",
                "eventId": "training-1",
                "value": True,
                "date": "2026-01-20",
                "evidence": [{"pageId": "doc-1:p1", "quote": "本学年完成了研究训练"}],
            }
        ],
    }
    context = {
        "student_id": "S001",
        "academic_year": 2025,
        "cutoff": "2026-09-01",
        "template": "balanced",
        "practice_id": "",
        "period": "2025—2026学年",
        "stage": "annual",
        "task_id": "task-1",
        "plans": [],
    }
    evaluation = score_rules(facts, context, pages)
    assert evaluation["ruleVersion"] == "annual-six-v1-trial"
    assert evaluation["dimensions"]["D2"]["score"] is None
    bundle = to_bundle(
        context,
        [
            {
                "document_id": "doc-1",
                "source_name": "报告.pdf",
                "sha256": "a" * 64,
                "kind": "annual",
            }
        ],
        pages,
    )
    assert bundle["schema_version"] == "1.0"
    assert bundle["student_id"] == "S001"
    assert bundle["documents"][0]["segments"][0]["segment_id"] == "doc-1:p1"
    assert bundle["input_context"]["sources"][0]["review_status"] == "pending"


def test_pipeline_uses_frozen_pdf_scope_and_keeps_page_evidence(
    submission_env, monkeypatch  # noqa: F811
):
    app, clients, ids = submission_env
    student, teacher = clients["student1"], clients["teacher"]
    ident, _, draft = paper(submission_env)
    url = f"/api/v1/submissions/{ident}/material-pipeline"
    options = {"period": "2025-2026", "consent": True}
    text = (
        f"Student {ids['student1']} completed research training this year. "
        "Complete annual record: one training event and zero submissions."
    )

    writer = PdfWriter()
    first = writer.add_blank_page(width=300, height=300)
    first[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/Font"),
                            NameObject("/Subtype"): NameObject("/Type1"),
                            NameObject("/BaseFont"): NameObject("/Helvetica"),
                        }
                    ),
                }
            ),
        }
    )
    content = DecodedStreamObject()
    content.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
    first.replace_contents(content)
    writer.add_blank_page(width=300, height=300)
    pdf = BytesIO()
    writer.write(pdf)
    upload = student.post(
        f"/api/v1/submissions/{ident}/files",
        files={"file": ("training.pdf", pdf.getvalue(), "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    file_id = upload.json()["id"]
    draft.update(expected_lock_version=1, file_ids=[file_id])
    assert (
        student.patch(f"/api/v1/submissions/{ident}/draft", json=draft).status_code
        == 200
    )

    monkeypatch.setenv("MATERIAL_PDFTOPPM_BIN", "missing-renderer-for-test")
    monkeypatch.setenv("MATERIAL_MODEL_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("MATERIAL_MODEL_NAME", "test-model")
    monkeypatch.setenv("MATERIAL_MODEL_API_KEY", "test-key")
    mocked_requests = []
    revoke_during_model_request = False

    def organize(endpoint, **options):
        mocked_requests.append(endpoint)
        if revoke_during_model_request:
            with app.state.sessions() as session:
                relation = session.scalar(
                    select(Supervision).where(
                        Supervision.teacher_id == ids["teacher"],
                        Supervision.student_id == ids["student1"],
                    )
                )
                relation.valid_to = "2000-01-01T00:00:00+00:00"
                session.commit()
        assert options["timeout"] == 120 and options["follow_redirects"] is False
        source = json.loads(options["json"]["messages"][1]["content"])
        assert [(page["id"], page["text"]) for page in source["pages"]] == [
            (f"{file_id}:p1", text),
            (f"{file_id}:p2", ""),
        ]
        identity = {"pageId": f"{file_id}:p1", "quote": ids["student1"]}
        training = {"pageId": f"{file_id}:p1", "quote": "completed research training"}
        observation = {
            "id": "training",
            "metric": "training",
            "eventId": "training",
            "value": True,
            "date": "2026-02-01",
            "evidence": [training],
        }
        coverage = {"pageId": f"{file_id}:p1", "quote": "Complete annual record"}
        facts = {
            "studentId": ids["student1"],
            "identityEvidence": [identity],
            "observations": [
                observation,
                {
                    **observation,
                    "id": "training-list",
                    "metric": "training_complete",
                    "evidence": [coverage],
                },
                {
                    **observation,
                    "id": "submission-list",
                    "metric": "submission_complete",
                    "evidence": [coverage],
                },
            ],
        }
        organized = {**facts, "observations": [], "unresolved": [], "ruleFacts": facts}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(organized)},
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx, "post", organize)
    assert TestClient(app).post(url, json=options).status_code == 401
    assert teacher.post(url, json=options).status_code == 404
    assert student.post(url, json={"period": "2025-2026"}).status_code == 422
    assert not mocked_requests
    submitted = post(
        student, f"/api/v1/submissions/{ident}/submit", {"expected_lock_version": 2}
    )
    assert submitted.status_code == 202, submitted.text
    response = teacher.post(url, json=options)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["evaluation"]["ruleVersion"] == "annual-six-v1-trial"
    assert list(result["evaluation"]["dimensions"]) == [
        "D1",
        "D2",
        "D3",
        "D4",
        "D5",
        "D6",
    ]
    assert result["evaluation"]["dimensions"]["D2"]["score"] == "30.00"
    assert "ocr_quality_notice" in {
        issue["code"] for issue in result["evaluation"]["issues"]
    }
    assert [(page["method"], page["quality"]) for page in result["pages"]] == [
        ("native", "accepted"),
        ("native", "failed"),
    ]
    quote = "completed research training"
    start = text.index(quote)
    assert result["bundle"]["evidenceIndex"][:1] == [
        {
            "factId": "training",
            "pageId": f"{file_id}:p1",
            "quote": quote,
            "documentId": file_id,
            "page": 1,
            "start": start,
            "end": start + len(quote),
            "valid": True,
        }
    ]
    assert student.post(url, json=options).json() == result
    revoke_during_model_request = True
    assert teacher.post(url, json=options).status_code == 404
    assert teacher.post(url, json=options).status_code == 404
    assert mocked_requests == ["https://example.test/v1/chat/completions"] * 3
