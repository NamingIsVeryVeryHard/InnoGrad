"""Version selection and authority across review, scoring and export."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from test_assessments import confirm_body, make_task, paper, scholarship, submit
from test_task_references import achievements, assessments, workflow
from test_teacher_agent_conversations import AppEnv
from test_workflow import post, submitted

from app.assessments.rules import eligible_scholarship_form, score_scholarship
from app.db import AssessmentReview, Decision, Supervision, Task
from app.worker import drain, process_exports, run_ai


def test_effective_scholarship_score_during_correction_and_revocation(
    app_env: AppEnv,
) -> None:
    app, clients, ids = app_env
    student, teacher, manager = (clients[r] for r in ("student1", "teacher", "manager"))
    task_id = make_task(app_env, "scholarship", students=("student1",))
    sid, v1, _ = submit(
        app_env, task_id, "scholarship", form=scholarship(papers=[paper()])
    )
    url = f"/api/v1/submissions/{sid}"
    assessment = url + "/assessment"
    rule = teacher.get(assessment).json()["rules"]["version"]
    body = confirm_body(v1)
    body["scores"]["papers"] = 12
    assert post(teacher, assessment, body, "score-v1").status_code == 200
    drain(app.state.sessions)

    correction = post(
        student,
        url + "/corrections",
        {
            "reason": "更正论文信息",
            "expected_lock_version": student.get(url).json()["lock_version"],
        },
    ).json()
    opened = post(
        manager,
        f"/api/v1/corrections/{correction['id']}/handle",
        {
            "outcome": "approve",
            "opinion": "同意",
            "expected_lock_version": correction["lock_version"],
        },
    ).json()
    with app.state.sessions.begin() as session:
        task = session.get(Task, task_id)
        task.requirements = {**task.requirements, "version": "revised-rule"}
    draft = student.get(url).json()["draft"]
    draft["form"]["papers"] = []
    saved = student.patch(
        url + "/draft", json={**draft, "expected_lock_version": opened["lock_version"]}
    )
    v2 = post(
        student,
        url + "/submit",
        {"expected_lock_version": saved.json()["lock_version"]},
    ).json()
    stale = student.post(
        url + "/ai-jobs",
        json={"version_id": v1["version_id"]},
        headers={"Idempotency-Key": "retry-replaced-version"},
    )
    assert stale.status_code == 409
    queue = teacher.get("/api/v1/review-queue").json()
    assert [(row["version_id"], row["business_status"]) for row in queue] == [
        (v2["version_id"], "pending_review")
    ]
    assert teacher.get(assessment).json()["suggestion"]["total"] == 0

    results_url = f"/api/v1/assessment-tasks/{task_id}/results"
    csv_url = f"/api/v1/assessment-tasks/{task_id}/export"

    def assert_effective(
        client, points=12, version_id=v1["version_id"], rule_version=rule
    ):
        (row,) = client.get(results_url).json()["rows"]
        assert (row["total"], row["version_id"], row["rule_version"]) == (
            points,
            version_id,
            rule_version,
        )
        exported = client.get(csv_url)
        (row,) = csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig")))
        assert (
            float(row["总分100"]),
            float(row["论文"]),
            row["提交版本"],
            row["规则版本"],
        ) == (points, points, version_id, rule_version)

    assert_effective(teacher)
    assert teacher.get(results_url).json()["rows"][0]["rank"] == 1
    export_id = post(teacher, "/api/v1/exports", {"submission_ids": [sid]}).json()["id"]
    download = f"/api/v1/exports/{export_id}/download"
    assert process_exports(app.state.sessions) == 1
    (record,) = teacher.get(download).json()["records"]
    assert record["version_id"] == v1["version_id"]
    assert (
        record["assessment"]["result"]["total"]
        == record["assessment"]["result"]["scores"]["papers"]
        == 12
    )

    with app.state.sessions.begin() as session:
        relation = session.scalar(
            select(Supervision).where(
                Supervision.teacher_id == ids["teacher"],
                Supervision.student_id == ids["student1"],
            )
        )
        relation_id, original_end = relation.id, relation.valid_to
        relation.valid_to = "2000-01-01T00:00:00+00:00"
    assert teacher.get("/api/v1/review-queue").json() == []
    for path in (assessment, results_url, csv_url, download):
        assert teacher.get(path).status_code == 404
    assert post(teacher, assessment, body, "score-v1").status_code == 404
    for client in (student, manager):
        assert_effective(client)

    with app.state.sessions.begin() as session:
        session.get(Supervision, relation_id).valid_to = original_end
    corrected = confirm_body(v2)
    corrected["scores"]["papers"] = 8
    assert post(teacher, assessment, corrected).status_code == 200
    assert_effective(teacher)
    drain(app.state.sessions)
    assert_effective(teacher, 8, v2["version_id"], "revised-rule")


def test_running_assessment_reused_and_late_result_cannot_replace_teacher_score(
    app_env, monkeypatch
):
    app, clients, _ = app_env
    monkeypatch.setenv("REVIEW_WORKFLOW", "agent")
    sid, first, _ = submit(app_env, make_task(app_env, "scholarship"), "scholarship")
    url = f"/api/v1/submissions/{sid}"
    teacher = clients["teacher"]
    body = confirm_body(first)
    body["scores"]["papers"] = 12
    job_body = {"version_id": first["version_id"]}

    def processor(pack, config, root):
        reused = post(teacher, url + "/ai-jobs", job_body)
        assert reused.json() == {"id": first["ai_job_id"], "status": "running"}
        assert post(teacher, url + "/assessment", body).status_code == 200
        return {"automatic_approval": False, "checks": [], "assessment": {"total": 99}}

    assert run_ai(app.state.sessions, processor=processor)
    assert (
        teacher.get(f"/api/v1/ai-jobs/{first['ai_job_id']}").json()["status"]
        == "succeeded"
    )
    data = teacher.get(url + "/assessment").json()
    assert data["history"][0]["result"]["total"] == 12
    assert data["history"][0]["result"]["original_suggestion"]["total"] == 0
    assert data["suggestion"]["total"] == 99
    retry = post(teacher, url + "/ai-jobs", job_body)
    assert retry.status_code == 202 and retry.json()["id"] != first["ai_job_id"]
    assert teacher.get(url).json()["status"] == "approved"


def test_concurrent_teacher_confirmations_commit_one_score(app_env):
    app, clients, _ = app_env
    sid, version, _ = submit(app_env, make_task(app_env, "scholarship"), "scholarship")
    url = f"/api/v1/submissions/{sid}/assessment"

    def confirm(score):
        body = confirm_body(version)
        body["scores"]["papers"] = score
        return post(clients["teacher"], url, body)

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(confirm, (10, 12)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    with app.state.sessions() as session:
        (review,) = session.scalars(select(AssessmentReview))
        (decision,) = session.scalars(select(Decision))
        assert review.version_id == decision.version_id == version["version_id"]
        assert review.result["total"] == winner["result"]["total"]


def test_scholarship_submission_freezes_archived_achievement_reference(app_env):
    app, clients, _ = app_env
    sid, _, _, achievement = submitted(app_env)
    decision = post(
        clients["teacher"],
        f"/api/v1/submissions/{sid}/decision",
        {
            "version_id": achievement["version_id"],
            "expected_lock_version": achievement["lock_version"],
            "outcome": "approved",
            "opinion": "已核对论文",
        },
    )
    assert decision.status_code == 200
    drain(app.state.sessions)
    task = make_task(app_env, "scholarship")
    application, version, _ = submit(app_env, task, "scholarship", reference_ids=[sid])
    detail = clients["teacher"].get(f"/api/v1/submissions/{application}").json()
    assert version["version_id"] == detail["current_version_id"]
    (reference,) = detail["versions"][0]["snapshot"]["references"]
    assert reference["version_id"] == achievement["version_id"]
    assert reference["recognition"] == "archived"
    assert reference["form"]["title"] == "测试论文"


def test_project_only_batch_preserves_unscored_scholarship_claims(
    app_env: AppEnv,
) -> None:
    teacher = app_env[1]["teacher"]
    task = assessments.make_task(
        app_env, "scholarship", reference_kinds=["research_project"]
    )
    form = assessments.scholarship(
        papers=[assessments.paper()], patent_preliminary=2, patent_application_only=1
    )
    sid, _, _ = assessments.submit(app_env, task, "scholarship", form=form)
    url = f"/api/v1/submissions/{sid}"
    scores = teacher.get(url + "/assessment").json()["suggestion"]["scores"]
    assert scores["papers"] == 0
    assert scores["patents"] == 0
    snapshot = teacher.get(url).json()["versions"][0]["snapshot"]
    saved = snapshot["form"]
    assert [item["title"] for item in saved["papers"]] == ["Synthetic Paper"]
    assert saved["patent_preliminary"] == 2
    assert saved["patent_application_only"] == 1
    scoring = snapshot["scoring_form"]
    assert scoring["papers"] == []
    assert scoring["patent_preliminary"] == 0
    assert scoring["patent_application_only"] == 0


def test_date_only_batch_scores_duplicate_paper_reference_once(app_env: AppEnv) -> None:
    sid, _, _, receipt = workflow.submitted(app_env)
    achievements.archive(app_env, sid, receipt)
    task = assessments.make_task(
        app_env, "scholarship", reference_start="2026-10-01", reference_end="2026-10-31"
    )
    declared = {**assessments.paper(), "title": "测试论文", "status": "revision"}
    application, _, _ = assessments.submit(
        app_env,
        task,
        "scholarship",
        form=assessments.scholarship(papers=[declared]),
        reference_ids=[sid, sid],
    )
    url = f"/api/v1/submissions/{application}/assessment"
    suggestion = app_env[1]["teacher"].get(url).json()["suggestion"]
    assert suggestion["scores"]["papers"] == 12
    (scored,) = suggestion["papers"]
    assert scored["status"] == "accepted"


def test_revised_title_of_same_doi_cannot_earn_points_twice() -> None:
    works = [
        {"title": "原题名", "doi": "10.1234/AbC", "publication_status": "accepted"},
        {
            "title": "正式题名",
            "article_url": "https://doi.org/10.1234/abc",
            "publication_status": "published",
        },
        {"title": "另一篇", "doi": "10.1234/abcd", "publication_status": "published"},
    ]
    refs = [
        {"kind": "paper", "recognition": "archived", "form": work} for work in works
    ]
    form = scholarship(papers=[paper(title=work["title"]) for work in works])
    scoring = eligible_scholarship_form(form, refs, {"reference_kinds": ["paper"]})
    assert score_scholarship(scoring)["scores"]["papers"] == 24
