import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol, cast
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import Client
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app import worker
from app.db import AttachmentAnalysis
from app.materials.parsing import AttachmentText
from app.seed_scenarios import docx_bytes
from app.submissions.attachment_analysis import attachment_candidates, run_analysis

AppEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]


class ReviewWorker(Protocol):
    def run_ai(self, factory: sessionmaker[Session], root: Path) -> bool: ...


class Candidate(BaseModel, strict=True, extra="forbid"):
    field: Literal[
        "title",
        "journal",
        "doi",
        "authors",
        "author_order",
        "publication_date",
        "patent_type",
        "application_number",
        "applicant",
        "inventors",
        "inventor_order",
        "application_date",
        "publication_number",
        "grant_number",
        "grant_date",
        "competition_name",
        "team_members",
        "organizer",
        "award_level",
        "award_date",
        "activity_name",
        "presentation_title",
        "location_or_organizer",
        "activity_date",
        "end_date",
        "software_name",
        "version",
        "copyright_holders",
        "registration_number",
        "registration_date",
        "project_name",
        "project_number",
        "approving_institution",
        "project_start_date",
        "project_end_date",
        "completion_date",
        "period",
    ]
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


def upload_document(
    app_env: AppEnv,
    filename: str,
    data: bytes,
    *,
    kind: str = "paper",
    use_agent: bool = False,
) -> tuple[str, str]:
    _, clients, ids = app_env
    owner = clients["student1"]
    created = owner.post(
        "/api/v1/submissions",
        headers={"Idempotency-Key": str(uuid4())},
        json={"kind": kind, "reviewer_id": ids["teacher"]},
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
        {
            "作者": "学生二、演示学生一",
            "期刊": "测试期刊",
            "DOI": "10.1234/example",
            "发表日期": "2024年2月29日",
        },
    )
    _, file_id = upload_document(app_env, "论文.docx", document)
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
        "authors": ("学生二\n演示学生一", "作者：学生二、演示学生一", "p-3"),
        "author_order": ("2", "作者：学生二、演示学生一", "p-3"),
        "journal": ("测试期刊", "期刊：测试期刊", "p-4"),
        "doi": ("10.1234/example", "DOI：10.1234/example", "p-5"),
        "publication_date": ("2024-02-29", "发表日期：2024年2月29日", "p-6"),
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


@pytest.mark.parametrize(
    ("kind", "heading", "fields"),
    [
        (
            "patent",
            "发明专利证书",
            [
                ("专利名称", "一种水质检测装置", "title", "一种水质检测装置"),
                ("专利类型", "发明", "patent_type", "发明"),
                ("申请号", "202410123456.7", "application_number", "202410123456.7"),
                ("申请人", "某大学", "applicant", "某大学"),
                ("发明人", "张华、李明", "inventors", "张华\n李明"),
                ("申请日", "2024年2月29日", "application_date", "2024-02-29"),
                ("申请公布号", "CN123456789A", "publication_number", "CN123456789A"),
                ("申请公布日", "2024-06-07", "publication_date", "2024-06-07"),
                ("授权公告号", "CN123456789B", "grant_number", "CN123456789B"),
                ("授权公告日", "2025-06-07", "grant_date", "2025-06-07"),
            ],
        ),
        (
            "competition",
            "获奖证书",
            [
                ("竞赛名称", "数学建模竞赛", "competition_name", "数学建模竞赛"),
                ("主办方", "数学学会", "organizer", "数学学会"),
                ("团队成员", "张华、李明", "team_members", "张华\n李明"),
                ("获奖等级", "一等奖", "award_level", "一等奖"),
                ("获奖日期", "2025年9月8日", "award_date", "2025-09-08"),
            ],
        ),
        (
            "exchange",
            "学术交流证明",
            [
                ("活动名称", "材料学论坛", "activity_name", "材料学论坛"),
                ("报告题目", "复合材料的制备", "presentation_title", "复合材料的制备"),
                ("活动地点", "上海", "location_or_organizer", "上海"),
                ("活动日期", "2025-06-01", "activity_date", "2025-06-01"),
                ("结束日期", "2025年6月3日", "end_date", "2025-06-03"),
            ],
        ),
        (
            "software_copyright",
            "计算机软件著作权登记证书",
            [
                ("软件全称", "图像分析系统", "software_name", "图像分析系统"),
                ("版本号", "V1.2", "version", "V1.2"),
                ("著作权人", "李明、张华", "copyright_holders", "李明\n张华"),
                ("登记号", "2025SR1234567", "registration_number", "2025SR1234567"),
                ("登记日期", "2025年3月5日", "registration_date", "2025-03-05"),
            ],
        ),
        (
            "research_project",
            "结题报告",
            [
                ("项目名称", "水质监测", "project_name", "水质监测"),
                ("项目编号", "KY-2025-01", "project_number", "KY-2025-01"),
                ("批准机构", "科研处", "approving_institution", "科研处"),
                ("项目开始日期", "2025年1月1日", "project_start_date", "2025-01-01"),
                ("项目结束日期", "2025年12月1日", "project_end_date", "2025-12-01"),
                ("本阶段完成日期", "2025年7月1日", "completion_date", "2025-07-01"),
                ("所属学年", "2024-2025", "period", "2024-2025"),
            ],
        ),
        (
            "research_project",
            "项目立项通知书",
            [
                ("项目开始日期", "2025-01-01", "project_start_date", "2025-01-01"),
                ("项目结束日期", "2025-12-01", "project_end_date", "2025-12-01"),
            ],
        ),
    ],
)
def test_explicit_labels_produce_auto_fill_candidates(
    app_env: AppEnv, kind: str, heading: str, fields: list[tuple[str, str, str, str]]
) -> None:
    app, clients, _ = app_env
    document = docx_bytes(heading, {label: raw for label, raw, _, _ in fields})
    _, file_id = upload_document(app_env, "证明.docx", document, kind=kind)
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert ready.suggested_kind == kind
    assert len(ready.candidates) == len(fields)
    assert {
        item.field: (item.value, item.quote, item.paragraph_id)
        for item in ready.candidates
    } == {
        field: (value, f"{label}：{raw}", f"p-{paragraph}")
        for paragraph, (label, raw, field, value) in enumerate(fields, start=3)
    }
    assert all(item.auto_fill and item.page_number is None for item in ready.candidates)


def test_analysis_preserves_edited_and_cleared_draft_fields(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    owner = clients["student1"]
    document = docx_bytes(
        "获奖证书", {"竞赛名称": "数学建模竞赛", "主办方": "数学学会"}
    )
    url, file_id = upload_document(app_env, "证明.docx", document, kind="competition")
    form = {"competition_name": "学生填写的竞赛", "organizer": ""}
    saved = owner.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": form,
            "file_ids": [file_id],
        },
    )
    assert saved.status_code == 200, saved.text
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(owner, file_id)
    assert {item.field for item in ready.candidates} == {
        "competition_name",
        "organizer",
    }
    assert owner.get(url).json()["draft"]["form"] == form


def test_unrelated_fields_and_invalid_dates_are_excluded(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    document = docx_bytes(
        "获奖证书",
        {
            "项目名称": "水质监测",
            "获奖日期": "2025年2月29日",
            "打印日期": "2025-03-01",
        },
    )
    _, file_id = upload_document(app_env, "证明.docx", document, kind="competition")
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert ready.candidates == []


def test_failed_pdf_analysis_allows_draft_and_submit(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    owner = clients["student1"]
    url, file_id = upload_document(app_env, "broken.pdf", b"%PDF-1.7 truncated")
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


@pytest.mark.parametrize("use_agent", [False, True])
def test_competition_agent_requires_consent_evidence_and_confirmation(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch, use_agent: bool
) -> None:
    app, clients, _ = app_env
    quote = "数学学会举办了本次竞赛。"
    document = docx_bytes(quote, {"获奖等级": "一等奖"})
    _, file_id = upload_document(
        app_env, "证明.docx", document, kind="competition", use_agent=use_agent
    )
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("AI_BASE_URL", "https://example.org")
    monkeypatch.setenv("AI_MODEL", "test")
    monkeypatch.setenv("AI_API_KEY", "test")
    suggestions = [
        {"field": "organizer", "value": "数学学会", "quote": quote},
        {"field": "competition_name", "value": "虚构竞赛", "quote": "参加虚构竞赛"},
        {"field": "award_date", "value": "2025-09-08", "quote": quote},
    ]
    agent = Mock(return_value=json.dumps({"candidates": suggestions}))
    monkeypatch.setattr("app.submissions.attachment_analysis.run_agent", agent)
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    expected = [
        Candidate(
            field="award_level",
            value="一等奖",
            quote="获奖等级：一等奖",
            page_number=None,
            paragraph_id="p-3",
            auto_fill=True,
        )
    ]
    if use_agent:
        agent.assert_called_once()
        expected.append(
            Candidate(
                field="organizer",
                value="数学学会",
                quote=quote,
                page_number=None,
                paragraph_id="p-1",
                auto_fill=False,
            )
        )
    else:
        agent.assert_not_called()
    assert sorted(ready.candidates, key=lambda item: item.field) == expected


@pytest.mark.parametrize("use_agent", [False, True])
def test_scanned_paper_doi_excludes_reference_pages(
    monkeypatch: pytest.MonkeyPatch, use_agent: bool
) -> None:
    front = "doi:https://doi.org/10.12669/pjms.39.4.7229"
    reference = "doi:10.12669/pjms.333.13258"
    blocks = [
        AttachmentText(
            text=text,
            page_number=page,
            paragraph_id=None,
            parser="ocr",
            ocr_confidence=0.98,
        )
        for page, text in enumerate([front, "19.BaladiZH,UmedaniLV.\n" + reference], 1)
    ]
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setattr("app.submissions.attachment_analysis.runtime_settings", Mock())
    response = {"field": "doi", "value": reference[4:], "quote": reference}
    monkeypatch.setattr(
        "app.submissions.attachment_analysis.run_agent",
        Mock(return_value=json.dumps({"candidates": [response]})),
    )
    (item,) = attachment_candidates("paper", blocks, "", use_agent)
    assert item["value"] == "10.12669/pjms.39.4.7229"
    assert item["page_number"] == 1 and item["quote"] == front
    assert not item["auto_fill"]


def test_ocr_date_requires_confirmation_even_at_high_confidence(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = app_env
    _, file_id = upload_document(app_env, "证明.pdf", b"%PDF-1.7", kind="competition")
    block = AttachmentText(
        text="获奖日期：2025年9月8日",
        page_number=2,
        paragraph_id=None,
        parser="ocr",
        ocr_confidence=0.99,
    )
    monkeypatch.setattr(
        "app.submissions.attachment_analysis.attachment_text",
        Mock(return_value=[block]),
    )
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert ready.candidates == [
        Candidate(
            field="award_date",
            value="2025-09-08",
            quote=block.text,
            page_number=2,
            paragraph_id=None,
            auto_fill=False,
        )
    ]


@pytest.mark.parametrize(
    ("line", "quote"),
    [
        ("预计完成日期：2025-06-01", "预计完成日期：2025-06-01"),
        ("预计完成日期：2025-06-01", "完成日期：2025-06-01"),
        ("planned completion date：2025-06-01", "planned completion date：2025-06-01"),
        ("planned completion date：2025-06-01", "completion date：2025-06-01"),
        ("截至2025-06-01已完成", "截至2025-06-01已完成"),
    ],
)
def test_project_agent_excludes_planned_and_as_of_dates(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch, line: str, quote: str
) -> None:
    app, clients, _ = app_env
    document = docx_bytes(line, {"本阶段完成日期": "2025-07-01"})
    _, file_id = upload_document(
        app_env, "结题报告.docx", document, kind="research_project", use_agent=True
    )
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("AI_BASE_URL", "https://example.org")
    monkeypatch.setenv("AI_MODEL", "test")
    monkeypatch.setenv("AI_API_KEY", "test")
    suggestion = {
        "field": "completion_date",
        "value": "2025-06-01",
        "quote": quote,
    }
    agent = Mock(return_value=json.dumps({"candidates": [suggestion]}))
    monkeypatch.setattr("app.submissions.attachment_analysis.run_agent", agent)
    assert run_analysis(app.state.sessions, app.state.file_root)
    agent.assert_called_once()
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert [
        (item.value, item.quote, item.auto_fill)
        for item in ready.candidates
        if item.field == "completion_date"
    ] == [("2025-07-01", "本阶段完成日期：2025-07-01", True)]


def paper_suggestions(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    response: str | Exception,
    student: str = "Ann",
) -> dict[str, Candidate]:
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setattr("app.submissions.attachment_analysis.runtime_settings", Mock())
    agent = (
        Mock(side_effect=response)
        if isinstance(response, Exception)
        else Mock(return_value=response)
    )
    monkeypatch.setattr("app.submissions.attachment_analysis.run_agent", agent)
    block = AttachmentText(text=text, page_number=1, paragraph_id=None, parser="native")
    result = attachment_candidates("paper", [block], student, True)
    agent.assert_called_once()
    return {str(item["field"]): Candidate.model_validate(item) for item in result}


@pytest.mark.parametrize(("student", "order"), [("Ann", "1"), ("Dan", "4")])
@pytest.mark.parametrize("language", ["json", ""])
def test_paper_suggestions_keep_source_spans(
    monkeypatch: pytest.MonkeyPatch, student: str, order: str, language: str
) -> None:
    title = "A study  of\r\nline breaks"
    byline = "Ann1, Ben2,\nCam3, Dan4"
    text = f"{title}\n{byline}\nJournal of Testing\nJune - August 2023"
    fields = [
        {
            "field": "title",
            "value": "A study of line breaks",
            "quote": "A study of\nline breaks",
        },
        {
            "field": "authors",
            "value": "Ann, Ben, Cam, Dan",
            "quote": byline.replace("\n", " "),
        },
        {
            "field": "journal",
            "value": "Journal of Testing",
            "quote": "Journal of Testing",
        },
        {
            "field": "publication_date",
            "value": "June - August 2023",
            "quote": "June - August 2023",
        },
    ]
    raw = json.dumps({"candidates": fields})
    items = paper_suggestions(
        monkeypatch, text, f" ```{language}\r\n{raw}\r\n``` ", student
    )
    assert set(items) == {"title", "authors", "author_order", "journal"}
    assert items["title"].value == "A study of line breaks"
    assert items["title"].quote == title
    assert items["authors"].value == "Ann\nBen\nCam\nDan"
    assert items["author_order"].value == order
    assert items["author_order"].quote == items["authors"].quote == byline
    assert all(
        not c.auto_fill and c.page_number == 1 and c.quote in text
        for c in items.values()
    )


@pytest.mark.parametrize(
    ("source", "quote", "value"),
    [
        ("Ann1, Ben2", "Ann1, Ben2", "Ben, Ann"),
        ("JoAnn1, Ben2", "Ann1, Ben2", "Ann, Ben"),
        ("A1nn1, Ben2", "A1nn1, Ben2", "Ann, Ben"),
        ("Ann2025, Ben2026", "Ann2025, Ben2026", "Ann, Ben"),
        ("Ann1, Ben", "Ann1, Ben", "Ann, Ben"),
        ("Ann1, Ben2,\nCam3", "Ann1, Ben2", "Ann, Ben"),
        ("Ann1, Ben2,\nCam3", "Ann1, Ben2,", "Ann, Ben"),
        ("Ann, Ben, Cam", "Ann, Ben, Cam", "Ann, Ben"),
        ("Ann,\nBen, Cam", "Ben, Cam", "Ben, Cam"),
    ],
)
def test_model_cannot_invent_or_truncate_a_byline(
    monkeypatch: pytest.MonkeyPatch, source: str, quote: str, value: str
) -> None:
    raw = json.dumps(
        {"candidates": [{"field": "authors", "value": value, "quote": quote}]}
    )
    assert not paper_suggestions(monkeypatch, source, raw)


@pytest.mark.parametrize("byline", ["Ann¹, Ben²", "Ann1, Ben2", "Ann 1, Ben 2"])
def test_original_numbered_byline_requires_confirmation(
    monkeypatch: pytest.MonkeyPatch, byline: str
) -> None:
    raw = json.dumps(
        {"candidates": [{"field": "authors", "value": byline, "quote": byline}]}
    )
    items = paper_suggestions(monkeypatch, byline, raw)
    assert items["authors"].value == "Ann\nBen"
    assert items["author_order"].value == "1"
    assert all(not item.auto_fill and item.quote == byline for item in items.values())


def test_duplicate_author_identity_has_no_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = paper_suggestions(monkeypatch, "作者：Ann1, Ann2", '{"candidates":[]}')
    assert list(items) == ["authors"]
    assert items["authors"].value == "Ann\nAnn"
    assert not items["authors"].auto_fill


def test_partial_inventor_list_cannot_suggest_student_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setattr("app.submissions.attachment_analysis.runtime_settings", Mock())
    response = {
        "candidates": [{"field": "inventors", "value": "李明", "quote": "李明"}]
    }
    monkeypatch.setattr(
        "app.submissions.attachment_analysis.run_agent",
        Mock(return_value=json.dumps(response)),
    )
    block = AttachmentText(text="张华、李明", page_number=1, paragraph_id=None)
    assert attachment_candidates("patent", [block], "李明", True) == []


def test_author_list_cut_by_segment_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    byline = "Ann1, Ben2"
    text = "x" * (12000 - len(byline) - 1) + "\n" + byline + ", Cam3"
    raw = json.dumps(
        {"candidates": [{"field": "authors", "value": "Ann, Ben", "quote": byline}]}
    )
    assert not paper_suggestions(monkeypatch, text, raw)


def test_label_cannot_auto_fill_truncated_byline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = paper_suggestions(monkeypatch, "作者：Ann, Ben,\nCam", '{"candidates":[]}')
    assert not items


def test_title_cannot_join_unrelated_spans(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = json.dumps(
        {"candidates": [{"field": "title", "value": "A study", "quote": "A study"}]}
    )
    for source in ("Astudy", "A new\nstudy", "Header\nReferences\nA study"):
        assert not paper_suggestions(monkeypatch, source, raw)


@pytest.mark.parametrize(
    "response",
    [
        TimeoutError("private"),
        'prefix {"candidates":[]}',
        '{"candidates":[{"field":"title","value":1,"quote":"private"}]}',
        '{"candidates":[{"field":"title","value":"private","quote":"private","auto_fill":true}]}',
        '{"candidates":[{"field":"title","value":"private","quote":"private"}]}'
        + " " * 1048576,
    ],
)
def test_agent_failure_preserves_rules(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    response: str | Exception,
) -> None:
    items = paper_suggestions(monkeypatch, "private\n期刊：已核验期刊", response)
    assert list(items) == ["journal"]
    assert items["journal"].auto_fill
    assert "private" not in caplog.text


def test_model_requires_verbatim_evidence_and_manual_confirmation(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = app_env
    document = docx_bytes("无标签标题", {"DOI": "invalid"})
    _, file_id = upload_document(app_env, "论文.docx", document, use_agent=True)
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
    url, file_id = upload_document(
        app_env, "论文.docx", docx_bytes("题目：原件标题", {})
    )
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
    _, file_id = upload_document(app_env, "论文.docx", document)
    assert run_analysis(app.state.sessions, app.state.file_root)
    ready = read_analysis(clients["student1"], file_id)
    assert ready.status == "ready"
    assert {item.value for item in ready.candidates} == {
        "第一标题",
        "第二标题",
        "演示学生一等",
    }
    assert all(not item.auto_fill for item in ready.candidates)


def test_expired_attachment_cannot_publish_before_reclaim(
    app_env: AppEnv, caplog: pytest.LogCaptureFixture
) -> None:
    app, clients, _ = app_env
    _, file_id = upload_document(app_env, "paper.docx", docx_bytes("标题", {}))
    start = datetime.now(UTC)
    expired = start + timedelta(minutes=11)
    with patch("app.submissions.attachment_analysis.datetime") as clock:
        clock.now.side_effect = [start, expired, expired, expired]
        caplog.set_level("INFO", logger="app.submissions.attachment_analysis")
        assert run_analysis(app.state.sessions, app.state.file_root)
        assert read_analysis(clients["student1"], file_id).status == "running"
        assert "outcome=lease_lost" in caplog.text and file_id in caplog.text
        assert run_analysis(app.state.sessions, app.state.file_root)
    assert read_analysis(clients["student1"], file_id).status == "ready"
    assert not run_analysis(app.state.sessions, app.state.file_root)


def test_reclaimed_attachment_rejects_old_failure(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    _, file_id = upload_document(app_env, "paper.docx", docx_bytes("标题", {}))
    factory: sessionmaker[Session] = app.state.sessions

    def reclaim(_meta: object, _root: object) -> list[AttachmentText]:
        with factory.begin() as session:
            session.get_one(AttachmentAnalysis, file_id).lease_until = "2000-01-01"
        from app.materials.parsing import attachment_text

        with patch(
            "app.submissions.attachment_analysis.attachment_text", attachment_text
        ):
            assert run_analysis(factory, app.state.file_root)
        return []

    with patch(
        "app.submissions.attachment_analysis.attachment_text", side_effect=reclaim
    ):
        assert run_analysis(factory, app.state.file_root)
    assert read_analysis(clients["student1"], file_id).status == "ready"
