import json
from pathlib import Path
from typing import TypedDict

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.access import relation
from app.worker import drain
from test_dsh_teacher_mcp import call
from test_teacher_agent_conversations import AppEnv
from test_workflow import post

AchievementCase = tuple[str, str, dict[str, object], str, str, str]


FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"


def fixture_json(path):
    return json.loads((FIXTURES / path).read_text(encoding="utf-8"))


def fixture_form(kind, path):
    data = fixture_json(path)
    if kind == "exchange":
        return next(case["form"] for case in data if case["mode"] == "talk")
    return data.get("form", data)


class SubmissionReceipt(TypedDict):
    version_id: str
    lock_version: int


def submit_record(
    env: AppEnv, kind: str, form: dict[str, object], proof_role: str | None = None,
) -> tuple[str, SubmissionReceipt]:
    _, clients, ids = env
    student = clients["student1"]
    created: Response = post(student, "/api/v1/submissions", {"kind": kind, "reviewer_id": ids["teacher"]})
    assert created.status_code == 201, created.text
    submission_id = created.json()["id"]
    url = f"/api/v1/submissions/{submission_id}"
    draft: dict[str, object] = {"expected_lock_version": 0, "form": form}
    if proof_role:
        proof = student.post(url + "/files", files={"file": ("proof.pdf", b"%PDF-1.7 synthetic", "application/pdf")})
        assert proof.status_code == 201, proof.text
        file_id = proof.json()["id"]
        draft.update(file_ids=[file_id], file_roles={file_id: proof_role})
    saved = student.patch(url + "/draft", json=draft)
    assert saved.status_code == 200, saved.text
    submitted: Response = post(student, url + "/submit", {"expected_lock_version": saved.json()["lock_version"]})
    assert submitted.status_code == 202, submitted.text
    return submission_id, submitted.json()


def approve(env, submission_id, submitted):
    _, clients, _ = env
    approved = post(clients["teacher"], f"/api/v1/submissions/{submission_id}/decision", {
        "expected_lock_version": submitted["lock_version"], "version_id": submitted["version_id"],
        "outcome": "approved", "opinion": "验收材料核验通过",
    })
    assert approved.status_code == 200, approved.text


def archive(env, submission_id, submitted):
    app, _, _ = env
    approve(env, submission_id, submitted)
    drain(app.state.sessions)


@pytest.fixture
def teacher(app_env):
    app, clients, _ = app_env
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + clients["teacher"].cookies["session"]
        yield client


@pytest.mark.parametrize(("kind", "tool", "path", "proof_role", "title", "arguments", "expected", "miss"), [
    ("software_copyright", "list_software_copyrights", "software-project-submissions/valid-software-registered.json",
     "copyright_certificate", "InnoGrad 研究生智能审核与成长管理辅助平台",
     {"year": 2026, "keyword": "innograd", "registration_number": "2026SR1234567"},
     {"registration_status": "registered", "registration_date": "2026-10-18"}, {"registration_status": "applying"}),
    ("research_project", "list_research_projects", "software-project-submissions/valid-research-project-minimal.json",
     None, "国家自然科学基金智能教育知识追踪子课题",
     {"date_from": "2026-11-12", "date_to": "2026-11-12", "student_role": "core_member"},
     {"student_role": "core_member", "completion_date": "2026-11-12"}, {"student_role": "lead"}),
    ("competition", "list_competitions", "competition-and-exchange/competition-valid.json",
     None, "全国研究生数学建模竞赛", {"year": 2026, "award_level": "国家级一等奖"},
     {"award_level": "国家级一等奖", "award_date": "2026-10-15", "proof_mode": "link_only",
      "publicity_url": "https://example.org/innograd/awards/2026-001"}, {"award_level": "校级二等奖"}),
    ("exchange", "list_academic_exchanges", "competition-and-exchange/exchange-modes.json",
     "presentation_proof", "教育人工智能青年学者论坛", {"degree": "博士", "participation_mode": "talk"},
     {"participation_mode": "talk", "activity_date": "2026-10-25", "reference_url": "https://example.org/conf/talk"},
     {"participation_mode": "poster"}),
    ("paper", "list_papers", "paper-external-article/valid-submission.json", "acceptance_proof",
     "合成论文：研究生培养材料追溯方法", {"year": 2026, "keyword": "材料追溯", "subject": "paper"},
     {"publication_status": "accepted", "acceptance_date": "2026-11-12"}, {"publication_status": "published"}),
], ids=["copyright", "project", "competition", "exchange", "paper-regression"])
def test_teacher_retrieves_known_record(app_env, teacher, kind, tool, path, proof_role, title, arguments, expected, miss):
    submission_id, submitted = submit_record(app_env, kind, fixture_form(kind, path), proof_role)
    archive(app_env, submission_id, submitted)
    listing = call(teacher, tool, arguments)
    assert listing["pagination"]["total"] == 1
    assert "metrics" not in listing and "drilldowns" not in listing
    assert call(teacher, tool, {"distinct_subject": "student"}, is_error=True)["code"] == "INVALID_ARGUMENTS"
    item, = listing["items"]
    assert item["title"] == title and item["submission_id"] == submission_id
    assert item["version_id"] == submitted["version_id"] and item["review_status"] == "archived"
    for key, value in expected.items():
        assert item[key] == value
    if proof_role:
        original, = item["files"]
        assert teacher.get(original["download_url"]).content == b"%PDF-1.7 synthetic"
    assert call(teacher, tool, {**arguments, **miss})["items"] == []
    assert call(teacher, tool, {"year": 2025})["items"] == []
    assert call(teacher, tool, {"degree": "硕士"})["items"] == []

    app, _, ids = app_env
    with app.state.sessions.begin() as session:
        relation(session, ids["teacher"], ids["student1"]).valid_to = "2000-01-01"
    assert call(teacher, tool, arguments)["items"] == []
    if proof_role:
        assert teacher.get(original["download_url"]).status_code == 404


def test_undated_copyright_and_pending_revision(app_env, teacher):
    _, clients, _ = app_env
    tool = "list_software_copyrights"
    form = fixture_json("software-project-submissions/valid-software-unregistered.json")["form"]
    submission_id, submitted = submit_record(app_env, "software_copyright", form)
    assert call(teacher, tool, {})["items"] == []
    archive(app_env, submission_id, submitted)
    assert call(teacher, tool, {"registration_status": "applying"})["items"][0]["version_id"] == submitted["version_id"]
    assert call(teacher, tool, {"year": 2026})["items"] == []

    url = f"/api/v1/submissions/{submission_id}"
    student = clients["student1"]
    update = post(student, url + "/updates", {
        "expected_lock_version": student.get(url).json()["lock_version"], "reason": "补充软件名称",
    })
    assert update.status_code == 200, update.text
    draft = student.patch(url + "/draft", json={
        "expected_lock_version": update.json()["lock_version"], "form": {**form, "software_name": "课堂互动新版"},
    })
    assert draft.status_code == 200, draft.text
    revision = post(student, url + "/submit", {"expected_lock_version": draft.json()["lock_version"]})
    assert revision.status_code == 202, revision.text
    assert call(teacher, tool, {"keyword": "新版"})["items"] == []
    assert call(teacher, tool, {})["items"][0]["title"] == form["software_name"]
    pending = call(teacher, tool, {"review_status": "pending_review", "keyword": "新版"})["items"]
    assert [row["version_id"] for row in pending] == [revision.json()["version_id"]]


@pytest.fixture(params=[
    ("software_copyright", "list_software_copyrights", "software-project-submissions/valid-software-registered.json",
     "software_name", "registration_date", "copyright_certificate"),
    ("research_project", "list_research_projects", "software-project-submissions/valid-research-project-minimal.json",
     "project_name", "completion_date", "experiment_report"),
    ("competition", "list_competitions", "competition-and-exchange/competition-valid.json",
     "competition_name", "award_date", "award_certificate"),
    ("exchange", "list_academic_exchanges", "competition-and-exchange/exchange-modes.json",
     "activity_name", "activity_date", "presentation_proof"),
], ids=["copyright", "project", "competition", "exchange"])
def achievement_case(request):
    kind, tool, path, title_key, date_key, role = request.param
    return kind, tool, fixture_form(kind, path), title_key, date_key, role


def test_selected_version_evidence(app_env: AppEnv, teacher: TestClient, achievement_case: AchievementCase) -> None:
    app, clients, _ = app_env
    kind, tool, form, title_key, date_key, role = achievement_case
    ident, first = submit_record(app_env, kind, form, role)
    archive(app_env, ident, first)

    url = f"/api/v1/submissions/{ident}"
    student = clients["student1"]
    opened = post(student, url + "/updates", {
        "expected_lock_version": student.get(url).json()["lock_version"], "reason": "更新成果和证明",
    })
    opened.raise_for_status()
    new_bytes = b"%PDF-1.7 version B"
    upload = student.post(url + "/files", files={"file": ("revision.pdf", new_bytes, "application/pdf")})
    upload.raise_for_status()
    file_id = upload.json()["id"]
    revised = {**form, title_key: "修订成果", date_key: "2026-12-01"}
    draft = student.patch(url + "/draft", json={
        "expected_lock_version": opened.json()["lock_version"], "form": revised,
        "file_ids": [file_id], "file_roles": {file_id: role},
    })
    draft.raise_for_status()
    submitted: Response = post(student, url + "/submit", {"expected_lock_version": draft.json()["lock_version"]})
    submitted.raise_for_status()
    second = submitted.json()

    def check(arguments, version, fields, name, content):
        item, = call(teacher, tool, arguments)["items"]
        assert item["submission_id"] == ident
        assert item["version_id"] == version["version_id"]
        assert item["review_status"] == arguments.get("review_status", "archived")
        assert (item["title"], item[date_key]) == (fields[title_key], fields[date_key])
        assert [file["name"] for file in item["files"]] == [name]
        download = teacher.get(item["files"][0]["download_url"])
        assert download.status_code == 200 and download.content == content

    original = (first, form, "proof.pdf", b"%PDF-1.7 synthetic")
    revision = (second, revised, "revision.pdf", new_bytes)
    check({}, *original)
    check({"review_status": "archived"}, *original)
    check({"review_status": "pending_review"}, *revision)
    approve(app_env, ident, second)
    check({}, *original)
    check({"review_status": "approved"}, *revision)
    drain(app.state.sessions)
    check({}, *revision)


def test_grade_round_trip(app_env: AppEnv, teacher: TestClient, achievement_case: AchievementCase) -> None:
    _, clients, ids = app_env
    kind, tool, form, _, _, role = achievement_case
    ident, submitted = submit_record(app_env, kind, form, role)
    archive(app_env, ident, submitted)
    url = f"/api/v1/students/{ids['student1']}/profile"
    for stored_grade in ("2023", "2023级"):
        clients["manager"].patch(url, json={
            "year": stored_grade, "major": "智能教育", "direction": "研究方向", "stage": "开题",
        }).raise_for_status()
        for grade in ("2023", "2023级"):
            listing = call(teacher, tool, {"grade": grade})
            assert listing["pagination"]["total"] == 1, (stored_grade, grade)
            item, = listing["items"]
            assert (item["submission_id"], item["grade"]) == (ident, stored_grade)
        assert call(teacher, tool, {"grade": "2024"})["items"] == []


def test_competition_pages_match_organizer_before_pagination(app_env, teacher):
    form = fixture_json("competition-and-exchange/competition-valid.json")
    ids = []
    for day, organizer in [("2026-10-15", "校团委"), ("2026-10-16", "校团委"), ("2026-10-17", "学院")]:
        submission_id, submitted = submit_record(app_env, "competition", {**form, "award_date": day, "organizer": organizer})
        archive(app_env, submission_id, submitted)
        ids.append(submission_id)
    filters = {"organizer": "校团委", "major": "智能教育", "page_size": 1}
    for page, submission_id in enumerate(reversed(ids[:2]), start=1):
        result = call(teacher, "list_competitions", {**filters, "page": page})
        assert result["pagination"] == {"page": page, "page_size": 1, "total": 2, "has_more": page == 1}
        assert [item["submission_id"] for item in result["items"]] == [submission_id]


def test_competition_award_filters_same_year_before_pagination(app_env, teacher):
    form = fixture_json("competition-and-exchange/competition-valid.json")
    expected = {}
    for level, day in [("国家级一等奖", "2026-10-15"), ("校级二等奖", "2026-10-16")]:
        record, submitted = submit_record(app_env, "competition", {**form, "award_level": level, "award_date": day})
        archive(app_env, record, submitted)
        expected[level] = record

    tool = "list_competitions"
    assert call(teacher, tool, {"year": 2026})["pagination"]["total"] == 2
    for level, record in expected.items():
        result = call(teacher, tool, {"year": 2026, "award_level": level, "page_size": 1})
        assert result["pagination"]["total"] == 1
        assert [item["submission_id"] for item in result["items"]] == [record]
    assert call(teacher, tool, {"year": 2026, "award_level": "国家级二等奖"})["items"] == []


def test_filters_reject_invalid_dates_and_fields_from_other_categories(teacher: TestClient) -> None:
    for arguments in (
        {"date_from": "2026-01-01"}, {"date_from": "2026-02-30", "date_to": "2026-03-01"},
        {"date_from": "2026-11-12", "date_to": "2026-11-01"},
        {"year": 2026, "date_from": "2026-01-01", "date_to": "2026-12-31"},
        {"student_role": "lead"}, {"participation_mode": "keynote"},
    ):
        error = call(teacher, "list_academic_exchanges", arguments, is_error=True)
        assert error["code"] == "INVALID_ARGUMENTS"
