import hashlib
import json
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
from httpx import Client
from sqlalchemy.orm import Session, sessionmaker
from test_attachment_analysis import ReviewWorker
from test_dsh_achievement_queries import SubmissionReceipt
from test_task_references import Form, assessments
from test_teacher_agent_conversations import AppEnv, post_json

from app import worker
from app.assessments import agent
from app.db import Idempotency
from app.seed_scenarios import docx_bytes


class Receipt(SubmissionReceipt):
    ai_job_id: str


def finish_review(env: AppEnv, job_id: str) -> None:
    app, clients, _ = env
    reviewer = cast(ReviewWorker, worker)
    assert reviewer.run_ai(app.state.sessions, Path(app.state.file_root))
    job = clients["teacher"].get(f"/api/v1/ai-jobs/{job_id}")
    assert job.status_code == 200, job.text
    assert job.json()["status"] == "succeeded", job.text


def submit(
    env: AppEnv,
    task: str,
    form: Form,
    name: str = "student1",
    *,
    queued: bool = False,
    document: bytes | None = None,
) -> tuple[str, Receipt, Form]:
    student = env[1][name]
    created = post_json(
        student, "/api/v1/submissions", {"kind": "scholarship", "task_id": task}
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    path = f"/api/v1/submissions/{sid}"
    if document is None:
        document = docx_bytes("合成奖学金证明", form)
    uploaded = student.post(f"{path}/files", files={"file": ("proof.docx", document)})
    assert uploaded.status_code == 201, uploaded.text
    draft: Form = {
        "form": form,
        "file_ids": [uploaded.json()["id"]],
        "reference_ids": [],
        "expected_lock_version": 0,
    }
    saved = student.patch(f"{path}/draft", json=draft)
    assert saved.status_code == 200, saved.text
    submitted = post_json(
        student,
        f"{path}/submit",
        {"expected_lock_version": saved.json()["lock_version"]},
    )
    assert submitted.status_code == 202, submitted.text
    receipt: Receipt = submitted.json()
    if not queued:
        finish_review(env, receipt["ai_job_id"])
    return sid, receipt, draft


def results(teacher: Client, url: str) -> dict[str, Form]:
    response = teacher.get(f"{url}/results")
    assert response.status_code == 200, response.text
    return {row["submission_id"]: row for row in response.json()["rows"]}


def item(row: Form) -> Form:
    return {
        key: row[key]
        for key in (
            "submission_id",
            "version_id",
            "expected_lock_version",
            "suggestion_id",
        )
    }


def applications(env: AppEnv, *, affiliation: str = "ecnu") -> tuple[str, str, str]:
    task = assessments.make_task(env, "scholarship")
    first, _, _ = submit(
        env,
        task,
        form=assessments.scholarship(papers=[assessments.paper()]),
    )
    paper = {**assessments.paper(), "grade": "CCF-B", "affiliation": affiliation}
    second, _, _ = submit(
        env, task, assessments.scholarship(papers=[paper]), "student2"
    )
    return f"/api/v1/assessment-tasks/{task}", first, second


def test_queued_review_blocks_batch_confirmation(app_env: AppEnv) -> None:
    teacher = app_env[1]["teacher"]
    task = assessments.make_task(app_env, "scholarship")
    url = f"/api/v1/assessment-tasks/{task}"
    form = assessments.scholarship(papers=[assessments.paper()])
    sid, receipt, _ = submit(app_env, task, form, queued=True)
    job = teacher.get(f"/api/v1/ai-jobs/{receipt['ai_job_id']}")
    assert job.json()["status"] == "queued"
    rows = results(teacher, url)
    assert rows[sid]["batch_eligible"] is False
    assert rows[sid]["suggestion_id"] is None
    pending = {**item(rows[sid]), "suggestion_id": receipt["ai_job_id"]}
    body = {"items": [pending], "note": "核对原件"}
    rejected = post_json(teacher, f"{url}/confirm-batch", body)
    assert rejected.status_code == 409, rejected.text
    assert results(teacher, url) == rows


def test_teacher_batch_replays_once_and_ranks_by_confirmed_score(
    app_env: AppEnv,
) -> None:
    teacher = app_env[1]["teacher"]
    url, first, second = applications(app_env)
    rows = results(teacher, url)
    for sid, score in ((first, 12), (second, 8)):
        row = rows[sid]
        assert row["batch_eligible"] is True, row
        assert row["suggestion_id"]
        assert row["review_reasons"] == []
        assert row["suggested_total"] == score
        assert row["total"] is None and row["rank"] is None
    body = {
        "items": [item(rows[second]), item(rows[first])],
        "note": "已对照论文原件核定",
    }
    endpoint = f"{url}/confirm-batch"
    done = post_json(teacher, endpoint, body, key="confirm-pair")
    assert done.status_code == 200, done.text
    replay = post_json(teacher, endpoint, body, key="confirm-pair")
    assert replay.status_code == 200 and replay.json() == done.json()
    confirmed = results(teacher, url)
    for sid, score, rank in ((first, 12, 1), (second, 8, 2)):
        row = confirmed[sid]
        assert (row["total"], row["rank"]) == (score, rank)
        assert row["batch_eligible"] is False
        detail = teacher.get(f"/api/v1/submissions/{sid}/assessment").json()
        assert len(detail["history"]) == 1
        assert detail["history"][0]["result"]["scores"]["papers"] == score


@pytest.mark.parametrize(
    "problem", ["version_id", "expected_lock_version", "suggestion_id", "affiliation"]
)
def test_invalid_second_item_leaves_both_pending(app_env: AppEnv, problem: str) -> None:
    teacher = app_env[1]["teacher"]
    url, first, second = applications(
        app_env, affiliation="unknown" if problem == "affiliation" else "ecnu"
    )
    rows = results(teacher, url)
    assert rows[first]["batch_eligible"] is True
    invalid = item(rows[second])
    assert invalid["suggestion_id"]
    if problem == "affiliation":
        assert rows[second]["batch_eligible"] is False
        assert rows[second]["review_reasons"]
    else:
        assert rows[second]["batch_eligible"] is True
        invalid[problem] = (
            0 if problem == "expected_lock_version" else rows[first][problem]
        )
        assert invalid[problem] != rows[second][problem]
    body = {"items": [item(rows[first]), invalid], "note": "已核对"}
    response = post_json(teacher, f"{url}/confirm-batch", body)
    assert response.status_code == 409, response.text
    assert results(teacher, url) == rows
    for sid in (first, second):
        detail = teacher.get(f"/api/v1/submissions/{sid}/assessment").json()
        assert detail["can_review"] is True and detail["history"] == []


def test_only_reviewer_can_confirm_selected_rows(app_env: AppEnv) -> None:
    clients = app_env[1]
    teacher = clients["teacher"]
    url, first, second = applications(app_env)
    rows = results(teacher, url)
    body = {"items": [item(rows[first])], "note": "仅核定已选择的申请"}
    for role in ("manager", "student1"):
        response = post_json(clients[role], f"{url}/confirm-batch", body)
        assert response.status_code == 403, response.text
    assert results(teacher, url) == rows
    approved = post_json(teacher, f"{url}/confirm-batch", body)
    assert approved.status_code == 200, approved.text
    updated = results(teacher, url)
    assert updated[first]["total"] == 12
    assert updated[second] == rows[second]


def test_rules_show_original_subjective_basis(
    app_env: AppEnv,
) -> None:
    teacher = app_env[1]["teacher"]
    task = assessments.make_task(app_env, "scholarship")
    research = "主持国家智慧教育平台评测系统研发，已上线。"
    service = "班长，组织社区科普志愿服务。"
    sid, _, _ = submit(
        app_env,
        task,
        form=assessments.scholarship(
            papers=[assessments.paper()],
            research_application=research,
            student_service=service,
        ),
    )
    suggestion = teacher.get(f"/api/v1/submissions/{sid}/assessment").json()[
        "suggestion"
    ]
    assert suggestion["source"] == "rules"
    assert suggestion["scores"]["papers"] == 12
    assert suggestion["scores"]["contribution"] == 12
    assert suggestion["scores"]["student_work"] == 3
    basis = json.dumps(suggestion, ensure_ascii=False)
    assert research in basis and service in basis
    url = f"/api/v1/assessment-tasks/{task}"
    row = results(teacher, url)[sid]
    assert row["batch_eligible"] is False
    assert row["review_reasons"]
    rejected = post_json(
        teacher, f"{url}/confirm-batch", {"items": [item(row)], "note": "核定申报"}
    )
    assert rejected.status_code == 409, rejected.text


@pytest.mark.parametrize(
    "service,work_score,service_score,model_work,model_service",
    [
        ("担任班长", 3, 0, 0, 4),
        ("协助班长", 0, 0, 8, 4),
        ("未担任班长", 0, 0, 8, 4),
        ("班长；班长；班长", 3, 0, 8, 4),
        ("参加社区志愿服务", 0, 1, 8, 0),
        ("", 0, 0, 8, 4),
    ],
)
@pytest.mark.parametrize("mode", ["rules", "chat"])
def test_self_reported_student_service_batch_confirmation(
    app_env: AppEnv,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    service: str,
    work_score: int,
    service_score: int,
    model_work: int,
    model_service: int,
) -> None:
    teacher = app_env[1]["teacher"]
    # Incorrect model scores with no service citations must not affect the self-report.
    response = Mock(
        return_value={
            "strategy": 0,
            "contribution": 0,
            "importance": 0,
            "completion": 0,
            "application": 0,
            "student_work": model_work,
            "social_service": model_service,
            "research_reason": "无科研应用。",
            "service_reason": "合成模型评分。",
            "service_source_ids": [],
        }
    )
    if mode == "chat":
        monkeypatch.setenv("AI_MODE", "chat")
        monkeypatch.setenv("AI_BASE_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("AI_MODEL", "synthetic-model")
        monkeypatch.setattr(agent, "request_structured", response)
    task = assessments.make_task(app_env, "scholarship")
    url = f"/api/v1/assessment-tasks/{task}"
    sid, _, _ = submit(
        app_env,
        task,
        assessments.scholarship(
            student_service=service, summary="我担任过班长并参加志愿服务。"
        ),
        document=docx_bytes("本附件记录合成实验室温湿度。", {}),
    )
    if mode == "chat":
        response.assert_called()
    detail = teacher.get(f"/api/v1/submissions/{sid}/assessment")
    assert detail.status_code == 200, detail.text
    suggestion = detail.json()["suggestion"]
    assert suggestion["source"] == (
        "rules" if mode == "rules" else "model_assisted_rules"
    )
    assert suggestion["scores"]["student_work"] == work_score
    assert suggestion["scores"]["social_service"] == service_score
    assert suggestion["total"] == work_score + service_score
    row = results(teacher, url)[sid]
    assert row["batch_eligible"] is True, row["review_reasons"]
    assert row["review_reasons"] == []
    assert row["suggested_total"] == work_score + service_score
    assert row["total"] is None
    confirmed = post_json(
        teacher, f"{url}/confirm-batch", {"items": [item(row)], "note": "核定申报"}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert results(teacher, url)[sid]["total"] == work_score + service_score
    detail = teacher.get(f"/api/v1/submissions/{sid}/assessment")
    assert detail.status_code == 200, detail.text
    (record,) = detail.json()["history"]
    assert record["result"]["scores"]["student_work"] == work_score
    assert record["result"]["scores"]["social_service"] == service_score


def test_self_reported_service_does_not_waive_paper_review(app_env: AppEnv) -> None:
    teacher = app_env[1]["teacher"]
    task = assessments.make_task(app_env, "scholarship")
    url = f"/api/v1/assessment-tasks/{task}"
    sid, _, _ = submit(
        app_env,
        task,
        assessments.scholarship(
            student_service="担任班长",
            papers=[{**assessments.paper(), "affiliation": "unknown"}],
        ),
    )
    row = results(teacher, url)[sid]
    assert row["batch_eligible"] is False
    assert row["review_reasons"]
    rejected = post_json(
        teacher, f"{url}/confirm-batch", {"items": [item(row)], "note": "核定申报"}
    )
    assert rejected.status_code == 409, rejected.text
    assert results(teacher, url)[sid]["total"] is None


def test_unscored_midterm_requires_individual_review(app_env: AppEnv) -> None:
    teacher = app_env[1]["teacher"]
    midterm = assessments.make_task(app_env, "midterm")
    report, _, _ = assessments.submit(app_env, midterm, "midterm")
    row = results(teacher, f"/api/v1/assessment-tasks/{midterm}")[report]
    assert row["suggested_total"] is None
    assert row["batch_eligible"] is False and row["review_reasons"]


def test_resubmission_invalidates_previously_selected_batch(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients = app_env[1]
    teacher = clients["teacher"]
    task = assessments.make_task(
        app_env, "scholarship", review_deadline="2100-01-01T00:00:00Z"
    )
    url = f"/api/v1/assessment-tasks/{task}"
    form = assessments.scholarship(papers=[assessments.paper()])
    sid, receipt, draft = submit(app_env, task, form)
    other, _, _ = submit(app_env, task, form, "student2")
    selected = results(teacher, url)
    path = f"/api/v1/submissions/{sid}"
    returned = post_json(
        teacher,
        f"{path}/assessment",
        {
            "version_id": receipt["version_id"],
            "expected_lock_version": receipt["lock_version"],
            "outcome": "returned",
            "note": "请补充论文信息",
            "scores": {},
        },
    )
    assert returned.status_code == 200, returned.text
    monkeypatch.setattr("app.db.now", lambda: "2100-01-01T00:00:00+00:00")
    assert (
        teacher.get(url + "/results").json()["publication_status"] == "ready_to_publish"
    )
    draft["expected_lock_version"] = returned.json()["lock_version"]
    student = clients["student1"]
    saved = student.patch(f"{path}/draft", json=draft)
    assert saved.status_code == 200, saved.text
    submitted = post_json(
        student,
        f"{path}/submit",
        {"expected_lock_version": saved.json()["lock_version"]},
    )
    assert submitted.status_code == 202, submitted.text
    finish_review(app_env, submitted.json()["ai_job_id"])
    current = results(teacher, url)
    assert current[sid]["version_id"] != selected[sid]["version_id"]
    body = {"items": [item(selected[other]), item(selected[sid])], "note": "核定原选项"}
    rejected = post_json(teacher, f"{url}/confirm-batch", body)
    assert rejected.status_code == 409, rejected.text
    assert results(teacher, url) == current


def test_publication_waits_for_missing_students_through_deadline(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients = app_env[1]
    teacher = clients["teacher"]
    task = assessments.make_task(app_env, "scholarship")
    base = f"/api/v1/assessment-tasks/{task}"
    submit(app_env, task, assessments.scholarship(papers=[assessments.paper()]))
    draft = post_json(
        clients["student2"],
        "/api/v1/submissions",
        {"kind": "scholarship", "task_id": task},
    )
    assert draft.status_code == 201
    monkeypatch.setattr("app.db.now", lambda: "2099-12-31T15:59:59+00:00")
    report = teacher.get(base + "/results").json()
    assert report["unsubmitted_count"] == 1
    assert not report["can_publish"] and report["publication_snapshot"] is None
    assert "1 人未提交" in report["publication_block_reason"]
    denied = post_json(teacher, base + "/publish", {})
    assert denied.status_code == 409
    assert report["publication_block_reason"] in denied.text
    monkeypatch.setattr("app.db.now", lambda: "2099-12-31T16:00:00+00:00")
    ready = teacher.get(base + "/results").json()
    assert ready["can_publish"] and ready["publication_block_reason"] is None
    assert post_json(teacher, base + "/publish", {}).status_code == 200
    student = clients["student2"]
    (listed,) = student.get("/api/v1/me/tasks").json()
    assert listed["publication_status"] == "published"
    assert listed["review_deadline"] is None
    path = "/api/v1/submissions/" + draft.json()["id"]
    assert (
        student.patch(
            path + "/draft", json={"form": {}, "expected_lock_version": 0}
        ).status_code
        == 409
    )
    upload = student.post(path + "/files", files={"file": ("proof.pdf", b"%PDF-1.7")})
    assert upload.status_code == 409


def test_published_task_rejects_first_draft_after_deadline(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients = app_env[1]
    task = assessments.make_task(app_env, "scholarship")
    submit(app_env, task, assessments.scholarship(papers=[assessments.paper()]))
    monkeypatch.setattr("app.db.now", lambda: "2099-12-31T16:00:00+00:00")
    publish = f"/api/v1/assessment-tasks/{task}/publish"
    assert post_json(clients["teacher"], publish, {}).status_code == 200
    response = post_json(
        clients["student2"],
        "/api/v1/submissions",
        {"kind": "scholarship", "task_id": task},
    )
    assert response.status_code == 409
    assert "成绩已发布" in response.text


def test_ready_to_publish_task_rejects_new_and_existing_draft_edits(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients = app_env[1]
    task = assessments.make_task(
        app_env,
        "scholarship",
        review_deadline="2099-12-31T16:00:00Z",
    )
    student = clients["student1"]
    monkeypatch.setattr("app.db.now", lambda: "2099-12-31T15:59:59+00:00")
    created = post_json(
        student,
        "/api/v1/submissions",
        {"kind": "scholarship", "task_id": task},
    )
    assert created.status_code == 201, created.text
    path = "/api/v1/submissions/" + created.json()["id"]
    draft = {
        "form": assessments.scholarship(),
        "expected_lock_version": 0,
    }
    saved = student.patch(path + "/draft", json=draft)
    assert saved.status_code == 200, saved.text

    monkeypatch.setattr("app.db.now", lambda: "2099-12-31T16:00:00+00:00")
    late_create = post_json(
        clients["student2"],
        "/api/v1/submissions",
        {"kind": "scholarship", "task_id": task},
    )
    assert late_create.status_code == 409
    assert "核对期已结束" in late_create.text
    late_draft = student.patch(
        path + "/draft",
        json={**draft, "expected_lock_version": saved.json()["lock_version"]},
    )
    assert late_draft.status_code == 409
    assert "核对期已结束" in late_draft.text
    upload = student.post(
        path + "/files",
        files={"file": ("proof.pdf", b"%PDF-1.7")},
    )
    assert upload.status_code == 409
    assert "核对期已结束" in upload.text


@pytest.mark.parametrize("with_reference_defaults", [False, True])
def test_creation_replays_existing_task_receipts(
    app_env: AppEnv, with_reference_defaults: bool
) -> None:
    app, clients, ids = app_env
    url = "/api/v1/cultivation-tasks"
    body = {
        "title": "历史任务",
        "deadline": "2099-01-01T00:00:00Z",
        "period": "2099",
        "reviewer_id": ids["teacher"],
        "student_ids": [ids["student1"]],
    }
    previous: Form = {
        **body,
        "rule_id": "annual-1",
        "assessment_profile": "balanced",
        "required_credits": None,
    }
    if with_reference_defaults:
        previous.update(reference_kinds=None, reference_start=None, reference_end=None)
    encoded = json.dumps(previous, sort_keys=True, ensure_ascii=False).encode()
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions.begin() as session:
        session.add(
            Idempotency(
                user_id=ids["manager"],
                operation=url,
                key="legacy-task",
                request_hash=hashlib.sha256(encoded).hexdigest(),
                response={"id": "original"},
            )
        )
    manager = clients["manager"]
    replay = post_json(manager, url, body, "legacy-task")
    assert replay.status_code == 201 and replay.json() == {"id": "original"}
    changed = {**body, "reference_kinds": ["paper"]}
    assert post_json(manager, url, changed, "legacy-task").status_code == 409


def test_late_first_submission_before_review_closes(app_env: AppEnv) -> None:
    task = assessments.make_task(
        app_env,
        "scholarship",
        deadline="2000-01-01T00:00:00Z",
        review_deadline="2099-01-01T00:00:00Z",
    )
    sid, _, _ = submit(
        app_env, task, assessments.scholarship(papers=[assessments.paper()])
    )
    detail = app_env[1]["student1"].get(f"/api/v1/submissions/{sid}").json()
    assert detail["versions"][0]["snapshot"]["late"] is True


def test_direct_publish_first_submission(app_env: AppEnv) -> None:
    teacher = app_env[1]["teacher"]
    task = assessments.make_task(app_env, "scholarship", students=("student1",))
    submit(app_env, task, assessments.scholarship(papers=[assessments.paper()]))
    publish = f"/api/v1/assessment-tasks/{task}/publish"
    assert post_json(teacher, publish, {}).status_code == 200


def test_publish_requires_recheck_after_student_correction(app_env: AppEnv) -> None:
    clients = app_env[1]
    teacher, student = clients["teacher"], clients["student1"]
    task = assessments.make_task(app_env, "scholarship", students=("student1",))
    url = f"/api/v1/assessment-tasks/{task}"
    paper = {**assessments.paper(), "grade": "其他SCI/EI/核心"}
    sid, receipt, draft = submit(app_env, task, assessments.scholarship(papers=[paper]))
    original = teacher.get(url + "/results").json()
    assert original["can_publish"] and original["rows"][0]["suggested_total"] == 3

    path = f"/api/v1/submissions/{sid}"
    corrected = post_json(
        student,
        path + "/assessment/correct",
        {
            "version_id": receipt["version_id"],
            "expected_lock_version": receipt["lock_version"],
        },
    )
    assert corrected.status_code == 200, corrected.text
    blocked = teacher.get(url + "/results").json()
    assert blocked["unsubmitted_count"] == 0 and not blocked["can_publish"]
    assert "更正" in blocked["publication_block_reason"]
    form = assessments.scholarship(papers=[{**paper, "grade": "SCI/SSCI三区"}])
    proof = docx_bytes("更正证明", form)
    uploaded = student.post(path + "/files", files={"file": ("proof.docx", proof)})
    assert uploaded.status_code == 201, uploaded.text
    draft.update(
        form=form,
        file_ids=[uploaded.json()["id"]],
        expected_lock_version=corrected.json()["lock_version"],
    )
    saved = student.patch(path + "/draft", json=draft)
    assert saved.status_code == 200, saved.text
    submitted = post_json(
        student,
        path + "/submit",
        {"expected_lock_version": saved.json()["lock_version"]},
    )
    assert submitted.status_code == 202, submitted.text
    finish_review(app_env, submitted.json()["ai_job_id"])

    publish = url + "/publish"
    assert post_json(teacher, publish, {"publish_note": "已核对"}).status_code == 409
    del teacher.cookies["publication_snapshot"]
    assert post_json(teacher, publish, {}).status_code == 409
    current = teacher.get(url + "/results").json()
    assert current["can_publish"] and current["rows"][0]["suggested_total"] == 4
    assert current["rows"][0]["total"] is None
    stale = {"publication_snapshot": original["publication_snapshot"]}
    assert post_json(teacher, publish, stale).status_code == 409
    fresh = {"publication_snapshot": current["publication_snapshot"]}
    assert post_json(teacher, publish, fresh).status_code == 200
    assert results(teacher, url)[sid]["total"] == 4


def test_review_deadline_on_task_creation(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, clients, ids = app_env
    url = "/api/v1/cultivation-tasks"
    body = {
        "title": "奖学金核对",
        "period": "2099",
        "deadline": "2099-01-01T12:00:00+08:00",
        "review_deadline": "2099-01-02T12:00:00+08:00",
        "reviewer_id": ids["teacher"],
        "student_ids": [ids["student1"]],
        "rule_id": "scholarship-1",
    }
    manager = clients["manager"]
    teacher = clients["teacher"]
    for role in ("teacher", "student1"):
        assert post_json(clients[role], url, body).status_code == 403
    for invalid in (
        {"review_deadline": "2099-01-02T12:00:00"},
        {"review_deadline": "2000-01-02T12:00:00Z", "deadline": "2000-01-01T12:00:00Z"},
        {"review_deadline": "2099-01-01T03:00:00Z"},
        {"rule_id": "annual-1"},
    ):
        assert post_json(manager, url, {**body, **invalid}).status_code == 422

    created = post_json(manager, url, body, "review-window")
    assert created.status_code == 201, created.text
    task = created.json()["id"]
    expected = "2099-01-02T04:00:00+00:00"
    assert teacher.get("/api/v1/me/tasks").json()[0]["review_deadline"] == expected
    sid, _, _ = submit(
        app_env, task, assessments.scholarship(papers=[assessments.paper()])
    )
    detail = f"/api/v1/submissions/{sid}/assessment"
    student = clients["student1"]
    assert student.get(detail).json()["can_correct"]
    base = f"/api/v1/assessment-tasks/{task}"
    report = teacher.get(base + "/results").json()
    assert report["review_deadline"] == expected and not report["can_publish"]
    assert post_json(teacher, base + "/publish", {}).status_code == 409

    monkeypatch.setattr("app.db.now", lambda: expected)
    assert not student.get(detail).json()["can_correct"]
    assert (
        teacher.get(base + "/results").json()["publication_status"]
        == "ready_to_publish"
    )
    assert post_json(teacher, base + "/publish", {}).status_code == 200
    frozen = teacher.patch(
        base,
        headers={"Idempotency-Key": "after-publication"},
        json={"review_deadline": "2100-01-01T00:00:00Z"},
    )
    assert frozen.status_code == 409


def test_update_review_deadline_on_existing_batch(app_env: AppEnv) -> None:
    clients = app_env[1]
    task = assessments.make_task(app_env, "midterm")
    url = f"/api/v1/assessment-tasks/{task}"
    teacher = clients["teacher"]
    assert teacher.get(url + "/results").json()["review_deadline"] is None
    headers = {"Idempotency-Key": "set-deadline"}
    body = {"review_deadline": "2100-01-01T12:00:00+08:00"}
    denied = clients["student1"].patch(url, headers=headers, json=body)
    assert denied.status_code == 403
    for invalid in ("2100-01-01T12:00:00", "2000-01-01T00:00:00Z"):
        rejected = teacher.patch(
            url, headers=headers, json={"review_deadline": invalid}
        )
        assert rejected.status_code == 422
    saved = teacher.patch(url, headers=headers, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["review_deadline"] == "2100-01-01T04:00:00+00:00"
    later = {"review_deadline": "2100-01-02T04:00:00+00:00"}
    assert teacher.patch(url, headers=headers, json=later).status_code == 409
    updated = clients["manager"].patch(url, headers=headers, json=later)
    assert updated.status_code == 200, updated.text
    assert teacher.patch(url, headers=headers, json=body).json() == saved.json()
    report = teacher.get(url + "/results").json()
    assert report["review_deadline"] == later["review_deadline"]
