"""Exercise assessment integrity through the public submission and review APIs."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, cast
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session, sessionmaker
from test_assessment_appeals import grade, revision, scores
from test_assessment_batch import Receipt, finish_review, item, results
from test_attachment_analysis import ReviewWorker
from test_dsh_achievement_queries import FIXTURES, submit_record
from test_task_references import Form, achievements, assessments
from test_teacher_agent_conversations import AppEnv
from test_teacher_agent_conversations import post_json as post

from app import worker
from app.assessments import agent
from app.assessments.annual import DIMENSIONS
from app.seed_scenarios import docx_bytes
from app.submissions import review


class ChatWorker(Protocol):
    def run_ai(
        self,
        factory: sessionmaker[Session],
        root: Path,
        processor: Callable[[Form, Form, Path], Form],
    ) -> bool: ...


def submit_document(
    env: AppEnv,
    task: str,
    kind: str,
    form: Form,
    document: bytes,
    reference_ids: list[str],
) -> tuple[str, Receipt]:
    student = env[1]["student1"]
    created = post(student, "/api/v1/submissions", {"kind": kind, "task_id": task})
    sid: str = created.raise_for_status().json()["id"]
    url = f"/api/v1/submissions/{sid}"
    uploaded = student.post(url + "/files", files={"file": ("proof.docx", document)})
    saved = student.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": form,
            "file_ids": [uploaded.raise_for_status().json()["id"]],
            "reference_ids": reference_ids,
        },
    )
    submitted = post(
        student,
        url + "/submit",
        {"expected_lock_version": saved.raise_for_status().json()["lock_version"]},
    )
    assert submitted.status_code == 202, submitted.text
    return sid, submitted.json()


def run_chat_review(
    env: AppEnv, monkeypatch: pytest.MonkeyPatch, receipt: Receipt, candidate: Form
) -> Form:
    app, clients, _ = env
    response = Mock(return_value=candidate)
    monkeypatch.setattr(agent, "request_structured", response)
    analyze = cast(Callable[[Form, Form, Path], Form], review.analyze)

    def processor(pack: Form, config: Form, root: Path) -> Form:
        return analyze(pack, {**config, "mode": "chat"}, root)

    runner = cast(ChatWorker, worker)
    job_url = f"/api/v1/ai-jobs/{receipt['ai_job_id']}"
    for _ in range(3):
        assert runner.run_ai(app.state.sessions, Path(app.state.file_root), processor)
        job = clients["teacher"].get(job_url).raise_for_status().json()
        if job["status"] in ("succeeded", "failed"):
            response.assert_called()
            return job["result"]
    pytest.fail("Assessment job did not finish")


def assert_batch_blocked(env: AppEnv, task: str, sid: str, receipt: Receipt) -> None:
    teacher = env[1]["teacher"]
    report = f"/api/v1/assessment-tasks/{task}"
    rows = results(teacher, report)
    row = rows[sid]
    selected = item(row)
    selected["suggestion_id"] = selected["suggestion_id"] or receipt["ai_job_id"]
    rejected = post(
        teacher,
        report + "/confirm-batch",
        {"items": [selected], "note": "批量核定"},
    )
    assert rejected.status_code == 409, rejected.text
    assert row["batch_eligible"] is False, row
    assert row["review_reasons"], row
    assert row["total"] is None and row["rank"] is None
    assert results(teacher, report) == rows
    detail = (
        teacher.get(f"/api/v1/submissions/{sid}/assessment").raise_for_status().json()
    )
    assert detail["can_review"] is True and detail["history"] == []


@pytest.mark.parametrize("achievement_kind", ["competition", "paper"])
@pytest.mark.parametrize("inflated", [False, True])
def test_archived_achievement_claims(
    app_env: AppEnv, achievement_kind: str, inflated: bool
) -> None:
    if achievement_kind == "competition":
        source: Form = json.loads(
            (FIXTURES / "competition-and-exchange/competition-valid.json").read_text(
                encoding="utf-8"
            )
        )
        source.update(award_level="校级三等奖", my_role="普通成员")
        declared = {
            "name": source["competition_name"],
            "level": "national" if inflated else "school",
            "award": "first" if inflated else "third",
            "role": "individual" if inflated else "member",
            "team_size": 3,
        }
        form = assessments.scholarship(competitions=[declared])
        expected = 0.5
        ref, receipt = submit_record(app_env, "competition", source)
    else:
        source = json.loads(
            (FIXTURES / "paper-external-article/valid-submission.json").read_text(
                encoding="utf-8"
            )
        )
        source.update(
            authors=[
                {"name": "合成作者一", "order": 1},
                {"name": "演示学生一", "order": 2},
                {"name": "合成作者三", "order": 3},
            ],
            author_order=2,
            author_identity="other_author",
            grade="CCF-B",
        )
        declared = {
            **assessments.paper(),
            "title": source["title"],
            "grade": "CCF-A" if inflated else "CCF-B",
            "role": "first" if inflated else "second",
        }
        form = assessments.scholarship(papers=[declared])
        expected = 4
        ref, receipt = submit_record(app_env, "paper", source, "acceptance_proof")
    achievements.archive(app_env, ref, receipt)
    app = app_env[0]
    assert cast(ReviewWorker, worker).run_ai(
        app.state.sessions, Path(app.state.file_root)
    )

    task = assessments.make_task(
        app_env, "scholarship", reference_kinds=[achievement_kind]
    )
    sid, submitted = submit_document(
        app_env, task, "scholarship", form, docx_bytes("申报证明", form), [ref]
    )
    finish_review(app_env, submitted["ai_job_id"])
    teacher = app_env[1]["teacher"]
    report = f"/api/v1/assessment-tasks/{task}"
    row = results(teacher, report)[sid]
    if inflated:
        assert_batch_blocked(app_env, task, sid, submitted)
    else:
        assert row["batch_eligible"] is True, row
        assert row["suggested_total"] == expected
        confirmed = post(
            teacher,
            report + "/confirm-batch",
            {"items": [item(row)], "note": "已核对归档成果"},
        )
        assert confirmed.status_code == 200, confirmed.text
        assert results(teacher, report)[sid]["total"] == expected


@pytest.mark.parametrize("kind", ["midterm", "scholarship"])
@pytest.mark.parametrize("supported", [False, True])
def test_docx_evidence_controls_batch_eligibility(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch, kind: str, supported: bool
) -> None:
    task = assessments.make_task(
        app_env, kind, **({"required_credits": 32} if kind == "midterm" else {})
    )
    cover = "封面：申请材料"
    content: Form = {}
    if kind == "midterm":
        form: Form = {
            "title": "合成中期报告",
            "summary": "研究阶段总结。",
            "plan": "完成论文和系统。",
        }
        evidence = [
            "博士二年级；本年度目标为完成论文和系统。",
            "课程学习已修满32学分。",
            "已阅读50篇文献并完成阅读报告。",
            "已完成科研训练并提交1篇论文。",
            "本人已完成实验设计、模型研发和系统测试。",
            "已完成智能教育场景的智能测评模型研发。",
            "已参加学术会议并作报告。",
            "系统已上线并在学校正式运行。",
        ]
        if supported:
            content = dict(zip(DIMENSIONS, evidence))
        expected = 100
        candidate: Form = {
            "dimensions": [
                {
                    "name": dimension,
                    "claim_present": True,
                    "observed_present": True,
                    "grade_known": dimension == DIMENSIONS[0],
                    "goal_count": 2 if dimension == DIMENSIONS[0] else 0,
                    "action_count": 3 if dimension == DIMENSIONS[4] else 0,
                    "target_status": "达标",
                    "basis": evidence[index] if supported else "已全部达标",
                    "source_ids": [f"B{index + 3:04d}" if supported else "B0001"],
                }
                for index, dimension in enumerate(DIMENSIONS)
            ],
            "ai_writing_note": "",
        }
    else:
        form = assessments.scholarship(
            research_application="计划学习新知识。",
            student_service="计划参与学生工作。",
        )
        candidate = {
            "strategy": 10,
            "contribution": 12,
            "importance": 10,
            "completion": 6,
            "application": 8,
            "student_work": 8,
            "social_service": 4,
            "research_reason": "负责人，国家级项目已正式上线。",
            "service_reason": "学生会主席并大量参加志愿服务。",
            "research_source_ids": ["B0001"],
            "service_source_ids": ["B0001"],
        }
        expected = 4
        if supported:
            service = "担任班长，组织社区科普志愿服务。"
            form = assessments.scholarship(student_service=service)
            content = {"学生工作与社会服务": service}
            candidate = {
                "strategy": 0,
                "contribution": 0,
                "importance": 0,
                "completion": 0,
                "application": 0,
                "student_work": 3,
                "social_service": 1,
                "research_reason": "无",
                "service_reason": service,
                "service_source_ids": ["S0001"],
            }
    sid, receipt = submit_document(
        app_env, task, kind, form, docx_bytes(cover, content), []
    )
    job = run_chat_review(app_env, monkeypatch, receipt, candidate)
    assert cover in json.dumps(job["blocks"], ensure_ascii=False)
    if supported:
        teacher = app_env[1]["teacher"]
        report = f"/api/v1/assessment-tasks/{task}"
        row = results(teacher, report)[sid]
        assert row["batch_eligible"] is True, row
        assert row["suggested_total"] == expected
        done = post(
            teacher,
            report + "/confirm-batch",
            {"items": [item(row)], "note": "已核对原文"},
        )
        assert done.status_code == 200, done.text
        assert results(teacher, report)[sid]["total"] == expected
    else:
        assert_batch_blocked(app_env, task, sid, receipt)


def test_resolve_appeal_before_correction_and_keep_history(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    student, teacher, manager = (clients[x] for x in ("student1", "teacher", "manager"))
    task = assessments.make_task(app_env, "scholarship")
    url, v1 = grade(app_env, task, "scholarship", "student1", scores=scores(8))
    endpoint = url + "/assessment/appeal"
    opened = (
        post(
            student, endpoint, {**revision(student, url, v1), "reason": "核定成绩有误"}
        )
        .raise_for_status()
        .json()
    )
    correction = (
        post(
            student,
            url + "/corrections",
            {"expected_lock_version": opened["lock_version"], "reason": "材料更正"},
        )
        .raise_for_status()
        .json()
    )
    handle = f"/api/v1/corrections/{correction['id']}/handle"
    approval = {
        "expected_lock_version": correction["lock_version"],
        "outcome": "approve",
        "opinion": "同意更正",
    }
    blocked = post(manager, handle, approval)
    assert blocked.status_code == 409, blocked.text
    still_pending = teacher.get(endpoint).raise_for_status().json()
    assert still_pending["can_resolve"] is True
    assert still_pending["appeals"][0]["id"] == opened["id"]
    assert student.get(url).json()["status"] == "archived"

    decision = {
        **revision(teacher, url, v1),
        "appeal_id": opened["id"],
        "note": "核对原件后调整成绩",
        "scores": scores(10),
    }
    resolved = post(teacher, endpoint + "/resolve", decision).raise_for_status().json()
    approved = (
        post(
            manager,
            handle,
            {**approval, "expected_lock_version": resolved["lock_version"]},
        )
        .raise_for_status()
        .json()
    )
    v2 = (
        post(
            student,
            url + "/submit",
            {"expected_lock_version": approved["lock_version"]},
        )
        .raise_for_status()
        .json()
    )
    assert v2["number"] == 2
    assert v2["version_id"] != v1
    post(
        teacher,
        url + "/assessment",
        {
            "version_id": v2["version_id"],
            "expected_lock_version": v2["lock_version"],
            "outcome": "approved",
            "note": "核对新版",
            "scores": scores(12),
        },
    ).raise_for_status()
    cast(Callable[[object], int], worker.drain)(app.state.sessions)
    for client in (student, teacher):
        history = client.get(endpoint).raise_for_status().json()
        (record,) = history["appeals"]
        assert record["id"] == opened["id"]
        assert record["version_id"] == v1
        assert record["reason"] == opened["reason"]
        assert record["response"] == decision["note"]
        assert record["original_result"]["total"] == 8
        assert record["updated_result"]["total"] == 10
        assert history["can_resolve"] is False
        detail = client.get(url + "/assessment").raise_for_status().json()
        assert {
            entry["version_id"]: entry["result"]["total"] for entry in detail["history"]
        } == {
            v1: 10,
            v2["version_id"]: 12,
        }
    assert student.get(endpoint).json()["can_appeal"] is True
    stale = post(
        teacher, endpoint + "/resolve", {**decision, **revision(teacher, url, v1)}
    )
    assert stale.status_code == 409, stale.text
