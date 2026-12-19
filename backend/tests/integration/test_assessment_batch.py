import json
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
from httpx import Client
from test_attachment_analysis import ReviewWorker
from test_dsh_achievement_queries import SubmissionReceipt
from test_task_references import Form, assessments
from test_teacher_agent_conversations import AppEnv, post_json

from app import worker
from app.assessments import agent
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


def test_resubmission_invalidates_previously_selected_batch(app_env: AppEnv) -> None:
    clients = app_env[1]
    teacher = clients["teacher"]
    task = assessments.make_task(app_env, "scholarship")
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
