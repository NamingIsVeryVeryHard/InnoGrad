from io import BytesIO
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import select

from app.db import Supervision
from app.materials import parsing
from app.materials.facts import PipelineError
from app.materials.pipeline import organize_materials, to_bundle
from app.materials.scoring import score_rules
from test_workflow import env as submission_env, paper, post  # noqa: F401


def patch_model(monkeypatch, handler):
    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.mark.parametrize(
    "stream, finish_reason", [(True, None), (True, "length"), (False, "stop")]
)
def test_material_model_requires_normal_finish(monkeypatch, stream, finish_reason):
    monkeypatch.setenv("MATERIAL_MODEL_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("MATERIAL_MODEL_NAME", "test-model")
    monkeypatch.setenv("MATERIAL_MODEL_API_KEY", "test-key")
    monkeypatch.setenv("MATERIAL_MODEL_STREAM", "1" if stream else "0")
    evidence = {"pageId": "p1", "quote": "S001"}
    facts = {"studentId": "S001", "identityEvidence": [evidence], "observations": []}
    organized = {**facts, "unresolved": [], "ruleFacts": facts}
    content = json.dumps(organized)

    def handler(request):
        assert json.loads(request.content)["stream"] is stream
        choice = {"finish_reason": finish_reason}
        if stream:
            choice["delta"] = {"content": content}
            event = json.dumps({"choices": [choice]})
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=f"data: {event}\n\ndata: [DONE]\n\n",
            )
        choice["message"] = {"content": content}
        return httpx.Response(200, json={"choices": [choice]})

    patch_model(monkeypatch, handler)
    context = {"student_id": "S001"}
    if stream:
        with pytest.raises(PipelineError, match="模型整理结果未正常结束"):
            organize_materials(context, [])
    else:
        assert organize_materials(context, []) == organized


def test_split_ocr_identity_requires_the_same_uuid(monkeypatch):
    student_id = "34e684fe-3a84-4fae-96fd-31ef0305d33e"
    raw = "Student 34e684fe-3a84-4fae-96fd-3 1\nef0305d33e."
    monkeypatch.setattr(parsing, "recognize_page", lambda *_: raw)
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=300)
    pdf = BytesIO()
    writer.write(pdf)
    pages = parsing.parse_pdf(pdf.getvalue(), "doc")
    assert pages[0]["text"] == f"Student {student_id}."
    assert pages[0]["quality"] == "review"
    facts = {
        "studentId": student_id,
        "identityEvidence": [{"pageId": "doc:p1", "quote": student_id}],
        "observations": [],
    }
    score_rules(facts, {"student_id": student_id, "academic_year": 2025}, pages)
    other_id = student_id[:-1] + "f"
    facts["studentId"] = other_id
    facts["identityEvidence"][0]["quote"] = other_id
    with pytest.raises(PipelineError, match="身份缺少可定位的原文证据"):
        score_rules(facts, {"student_id": other_id, "academic_year": 2025}, pages)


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


@pytest.mark.parametrize(
    ("submission_quote", "coverage_period", "coverage_date", "expected_score"),
    [
        ("2025—2026学年全年投稿清单完整，共零项。", "2025—2026学年", None, "30.00"),
        ("2025—2026学年全年投稿清单完整，共零项。", None, None, "30.00"),
        ("Full 2025-2026 academic year: zero submissions.", None, None, "30.00"),
        ("Full 2025-2026 academic year: zero submissions.", "2025-2026 academic year", None, "30.00"),
        ("Full 2024-2025 academic year: zero submissions.", None, None, None),
        (
            "2025—2026学年至10月31日的投稿清单完整，共零项。",
            "2025—2026学年",
            None,
            None,
        ),
        ("2026-09-01 投稿清单完整，共零项。", None, "2026-09-01", None),
        (
            "2026—2027学年至2026-09-01的投稿清单完整，共零项。",
            "2026—2027学年",
            "2026-09-01",
            None,
        ),
        (
            "截至2026-09-01，2025—2026学年全年投稿清单完整，共零项。",
            "2025—2026学年",
            "2026-09-01",
            "30.00",
        ),
        ("2025—2026学年第一学期投稿清单完整，共零项。", "2025—2026学年", None, None),
        ("投稿全年清单完整，共零项。", None, None, None),
        ("投稿全年清单完整，共零项。", "2025—2026学年", None, None),
        ("2024—2025学年投稿清单完整，共零项。", "2024—2025学年", None, None),
        (
            "2025—2026学年至2025-10-31的投稿清单完整，共零项。",
            "2025—2026学年",
            "2025-10-31",
            None,
        ),
        (
            "2025—2026学年截至2025年12月5日的投稿清单完整，共零项。",
            "2025—2026学年",
            "2025-12-05",
            "30.00",
        ),
        (
            "2025—2026学年至10月31日的投稿清单完整，共零项。",
            "2025—2026学年",
            "2025-12-05",
            None,
        ),
    ],
)
def test_coverage_requires_evidence_in_the_evaluation_period(
    submission_quote,
    coverage_period,
    coverage_date,
    expected_score,
):
    page_id = "report:p1"
    identity = "学号 S001"
    event_quote = "2025-10-17 完成科研训练。"
    old_event_quote = "2024-10-17 未完成另一学年同名科研训练。"
    training_quote = "2025—2026学年全年训练清单完整，共一项。"
    old_training_quote = "2024—2025学年训练清单不完整。"
    pages = [
        {
            "id": page_id,
            "text": "\n".join(
                (
                    identity,
                    event_quote,
                    old_event_quote,
                    training_quote,
                    old_training_quote,
                    submission_quote,
                )
            ),
            "quality": "accepted",
        }
    ]
    records = [
        ("event", "training", "2025-10-17", None, True, event_quote),
        ("old-event", "training", "2024-10-17", None, False, old_event_quote),
        (
            "training-list",
            "training_complete",
            None,
            "2025—2026学年",
            True,
            training_quote,
        ),
        (
            "old-training-list",
            "training_complete",
            None,
            "2024—2025学年",
            None,
            old_training_quote,
        ),
        (
            "submission-list",
            "submission_complete",
            coverage_date,
            coverage_period,
            True,
            submission_quote,
        ),
    ]
    facts = {
        "studentId": "S001",
        "identityEvidence": [{"pageId": page_id, "quote": identity}],
        "observations": [
            {
                "id": fact_id,
                "metric": metric,
                "eventId": "same-type",
                "date": event_date,
                "coveragePeriod": period,
                "value": value,
                "evidence": [{"pageId": page_id, "quote": quote}],
            }
            for fact_id, metric, event_date, period, value, quote in records
        ],
    }
    context = {"student_id": "S001", "academic_year": 2025, "cutoff": "2025-12-05"}
    evaluation = score_rules(facts, context, pages)
    dimension = evaluation["dimensions"]["D2"]
    assert dimension["score"] == expected_score
    assert "old-event" not in dimension["factIds"]
    assert "old-training-list" not in dimension["factIds"]


def test_pipeline_uses_frozen_pdf_scope_and_keeps_page_evidence(
    submission_env, monkeypatch  # noqa: F811
):
    app, clients, ids = submission_env
    student, teacher = clients["student1"], clients["teacher"]
    ident, _, draft = paper(submission_env)
    url = f"/api/v1/submissions/{ident}/material-pipeline"
    options = {"period": "2025-2026", "consent": True}
    training_text = "On 2026-02-01, completed research training."
    coverage_text = "Complete record for the full 2025-2026 academic year: one training event and zero submissions."
    text = f"Student {ids['student1']}. {training_text} {coverage_text}"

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
    monkeypatch.delenv("MATERIAL_MODEL_STREAM", raising=False)
    mocked_requests = []
    revoke_during_model_request = False

    def organize(request):
        mocked_requests.append(str(request.url))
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
        assert request.headers["authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        assert body["stream"] is True
        assert body["model"] == "test-model"
        assert body["response_format"] == {"type": "json_object"}
        source = json.loads(body["messages"][1]["content"])
        assert [(page["id"], page["text"]) for page in source["pages"]] == [
            (f"{file_id}:p1", text),
        ]
        identity = {"pageId": f"{file_id}:p1", "quote": ids["student1"]}
        training = {"pageId": f"{file_id}:p1", "quote": training_text}
        observation = {
            "id": "training",
            "metric": "training",
            "eventId": "training",
            "value": True,
            "date": "2026-02-01",
            "evidence": [training],
        }
        coverage = {
            **observation,
            "date": None,
            "coveragePeriod": "2025-2026",
            "evidence": [{"pageId": f"{file_id}:p1", "quote": coverage_text}],
        }
        facts = {
            "studentId": ids["student1"],
            "identityEvidence": [identity],
            "observations": [
                observation,
                {
                    **coverage,
                    "id": "training-list",
                    "metric": "training_complete",
                },
                {
                    **coverage,
                    "id": "submission-list",
                    "metric": "submission_complete",
                },
            ],
        }
        organized = {**facts, "observations": [], "unresolved": [], "ruleFacts": facts}
        content = json.dumps(organized)
        events = [
            {"choices": [{"delta": {"content": content[:101]}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": content[101:]}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(f"data: {json.dumps(event)}\n\n" for event in events)
            + "data: [DONE]\n\n",
        )

    patch_model(monkeypatch, organize)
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
    assert result["organization"]["unresolved"] == [
        {
            "code": "unreadable_page",
            "message": "第 2 页未提取到可用文字，请核对原件",
            "evidence": [],
        }
    ]
    assert [fact["date"] for fact in result["bundle"]["facts"]["observations"]] == [
        "2026-02-01",
        None,
        None,
    ]
    assert [
        fact.get("coveragePeriod") for fact in result["bundle"]["facts"]["observations"]
    ] == [None, "2025-2026", "2025-2026"]
    quote = training_text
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
