"""年度报告疑点按项分流及角色权限回归。"""

import secrets

import httpx
from fastapi.testclient import TestClient

from app.access import password_hash
from app.db import AIJob, AnnualReview, Supervision, User, Version, now
from app.materials.parsing import parse_file
from app.worker import drain, run_ai
from test_annual_worker_delivery import accepted, processor, upload, no_teacher_task
from test_workflow import post

pytest_plugins = ["test_annual_worker_delivery"]


def _scope_teacher(app, student_id):
    credential = secrets.token_urlsafe(24)
    with app.state.sessions.begin() as session:
        teacher = User(
            username="other_teacher",
            name="其他指导教师",
            role="teacher",
            password_hash=password_hash(credential),
        )
        session.add(teacher)
        session.flush()
        session.add(
            Supervision(student_id=student_id, teacher_id=teacher.id, valid_from=now())
        )
    client = TestClient(app)
    login = accepted(
        client.post(
            "/api/v1/auth/login",
            json={"username": "other_teacher", "password": credential},
        )
    )
    client.headers["X-CSRF-Token"] = login["csrf_token"]
    return client


def _student_pending(client):
    return accepted(client.get("/api/v1/workbench/summary"))["todos"]["pending"]


def test_repeated_conflict_stays_with_student_until_explicit_appeal(annual):
    app, clients, url, fid, form, initial = annual
    teacher, student = clients["teacher"], clients["student1"]
    factory, root = app.state.sessions, app.state.test_file_root
    assert _student_pending(student)["count"] == 0
    second = upload(student, url, "proof-article-page.pdf")
    detail = accepted(student.get(url))
    lock = accepted(
        student.patch(
            url + "/draft",
            json={
                "expected_lock_version": detail["lock_version"],
                "form": form,
                "file_ids": [fid, second],
            },
        )
    )
    version = accepted(
        post(student, url + "/submit", {"expected_lock_version": lock["lock_version"]})
    )
    assert version["version_id"] != initial["version_id"]

    def conflict(pack, config, files):
        result = processor(pack, config, files, missing=True)
        if len(pack["files"]) != 2:
            return result
        parsed, limitations = parse_file(pack["files"][1], files)
        assert not limitations
        block = parsed[0]
        evidence = {k: block[k] for k in ("file_id", "page_number", "paragraph_id")}
        evidence["quote"] = block["text"].splitlines()[0]
        result["blocks"].extend(parsed)
        result["checks"][-1].update(
            issue_kind="conflicting_evidence",
            evidence=[*result["checks"][-1]["evidence"], evidence],
        )
        return result

    assert run_ai(factory, root, conflict)
    assert run_ai(factory, root, conflict)
    detail = accepted(student.get(url))
    review = detail["annual_review"]
    assert review["state"] == "needs_evidence"
    assert (
        _student_pending(student)["items"][0]["annual_review"]["state"]
        == "needs_evidence"
    )
    no_teacher_task(clients, url)
    base = {"issue_id": "submission_date", "version_id": version["version_id"]}
    payload = {
        **base,
        "expected_lock_version": detail["lock_version"],
        "file_id": fid,
        "page_number": 1,
        "note": "请对比两份原件中的投稿日期",
    }
    response = accepted(
        post(student, url + "/annual-review/supplement", payload, "supplement-conflict")
    )
    assert (
        accepted(
            post(
                student,
                url + "/annual-review/supplement",
                payload,
                "supplement-conflict",
            )
        )
        == response
    )
    assert _student_pending(student)["count"] == 0
    assert run_ai(factory, root, conflict)

    detail = accepted(student.get(url))
    view = detail["annual_review"]
    assert (
        view["state"] == "needs_evidence"
        and view["can_supplement"]
        and view["can_edit"]
    )
    assert _student_pending(student)["count"] == 1
    assert view["issues"][0]["issue_kind"] == "conflicting_evidence"
    assert {e["file_id"] for e in view["issues"][0]["evidence"]} == {fid, second}
    assert detail["effective_archive"] is None
    no_teacher_task(clients, url)
    assert (
        post(
            teacher,
            url + "/annual-review/decision",
            {
                **base,
                "expected_lock_version": detail["lock_version"],
                "outcome": "approved",
                "opinion": "确认日期",
            },
        ).status_code
        == 409
    )
    appeal_note = "我已核对两处日期，申请复核本项。"
    accepted(
        post(
            student,
            url + "/annual-review/appeal",
            {
                **base,
                "expected_lock_version": detail["lock_version"],
                "note": appeal_note,
            },
        )
    )
    detail = accepted(teacher.get(url))
    view = detail["annual_review"]
    assert view["can_decide"] and view["state"] == "disputed"
    assert len(view["issues"]) == 1
    dispute = view["issues"][0]
    assert dispute["student_note"] == appeal_note
    assert {e["file_id"] for e in dispute["evidence"]} == {fid, second}
    assert _student_pending(student)["count"] == 0
    assert len(accepted(teacher.get("/api/v1/review-queue"))) == 1
    assert len(accepted(clients["manager"].get("/api/v1/review-queue"))) == 1

    other = _scope_teacher(app, detail["student_id"])
    assert accepted(other.get(url))["annual_review"]["issues"] == []
    assert accepted(other.get("/api/v1/review-queue")) == []
    decision = {
        **base,
        "expected_lock_version": detail["lock_version"],
        "outcome": "approved",
        "opinion": "比对原件后认定投稿日期",
    }
    path = url + "/annual-review/decision"
    assert post(other, path, decision).status_code == 403
    assert post(student, path, decision).status_code == 403
    assert post(clients["operator"], path, decision).status_code == 404
    assert (
        post(
            teacher,
            url + "/decision",
            {key: val for key, val in decision.items() if key != "issue_id"},
        ).status_code
        == 409
    )
    other_id = accepted(other.get("/api/v1/me"))["id"]
    manager = clients["manager"]
    reassigned = accepted(
        post(
            manager,
            url + "/reviewer",
            {
                "reviewer_id": other_id,
                "expected_lock_version": detail["lock_version"],
                "reason": "交由另一位授权教师裁定",
            },
        )
    )
    assert accepted(teacher.get("/api/v1/review-queue")) == []
    assert _student_pending(teacher)["count"] == 0
    (queued,) = accepted(other.get("/api/v1/review-queue"))
    assert queued["submission_id"] == detail["id"] and queued["institution_required"]
    assert _student_pending(other)["items"][0]["id"] == detail["id"]
    assert not accepted(teacher.get(url))["annual_review"]["can_decide"]
    assert accepted(other.get(url))["annual_review"]["can_decide"]

    decision["expected_lock_version"] = reassigned["lock_version"]
    assert post(teacher, path, decision).status_code == 403
    final = accepted(post(other, path, decision, "adjudicate-conflict"))
    assert accepted(post(other, path, decision, "adjudicate-conflict")) == final
    drain(factory)
    detail = accepted(student.get(url))
    assert detail["status"] == "archived"
    assert (
        detail["annual_review"]["issues"][0]["decision"]["opinion"]
        == decision["opinion"]
    )
    assert _student_pending(student)["count"] == 0
    no_teacher_task(clients, url)


def test_legacy_supplement_with_missing_agent_config_is_technical(annual, monkeypatch):
    app, clients, url, fid, _, version = annual
    student, operator = clients["student1"], clients["operator"]
    factory, root = app.state.sessions, app.state.test_file_root
    with factory.begin() as session:
        session.delete(session.get(AnnualReview, version["version_id"]))
        frozen = session.get(Version, version["version_id"])
        frozen.snapshot = {**frozen.snapshot, "review_workflow": "simulation"}
        job = session.get(AIJob, version["ai_job_id"])
        job.input_pack = {**job.input_pack, "snapshot": frozen.snapshot}
        job.status = "succeeded"
        job.result = processor(job.input_pack, job.config, root, missing=True)
    row = accepted(student.get(url))
    assert row["annual_review"]["state"] == "needs_evidence"
    assert _student_pending(student)["count"] == 1
    monkeypatch.delenv("AI_BASE_URL")
    supplement = accepted(
        post(
            student,
            url + "/annual-review/supplement",
            {
                "version_id": version["version_id"],
                "expected_lock_version": row["lock_version"],
                "issue_id": "submission_date",
                "note": "请看通知书第 1 页",
                "file_id": fid,
                "page_number": 1,
            },
        )
    )
    assert accepted(student.get(url))["annual_review"]["state"] == "operations"
    assert _student_pending(student)["count"] == 0
    no_teacher_task(clients, url)
    queue = "/api/v1/annual-review/operations"
    assert accepted(operator.get(queue))[0]["job_id"] == supplement["id"]
    monkeypatch.setenv("AI_BASE_URL", "http://127.0.0.1:1")
    accepted(post(operator, f"{queue}/{supplement['id']}/retry", {}))
    assert run_ai(factory, root, processor)
    drain(factory)
    assert (
        accepted(student.get(url))["effective_archive"]["version_id"]
        == version["version_id"]
    )


def test_returned_dispute_remains_readable_after_replacement(annual):
    app, clients, url, _, _, version = annual
    old_id = version["ai_job_id"]
    student, teacher = clients["student1"], clients["teacher"]
    factory, root = app.state.sessions, app.state.test_file_root
    assert run_ai(factory, root, lambda *args: processor(*args, missing=True))
    base = {"version_id": version["version_id"], "issue_id": "submission_date"}
    note = "对投稿日期结论申诉。"
    opinion = "请按正式通知书修订投稿日期。"
    row = accepted(student.get(url))
    appealed = accepted(
        post(
            student,
            url + "/annual-review/appeal",
            {**base, "expected_lock_version": row["lock_version"], "note": note},
        )
    )
    returned = accepted(
        post(
            teacher,
            url + "/annual-review/decision",
            {
                **base,
                "expected_lock_version": appealed["lock_version"],
                "outcome": "returned",
                "opinion": opinion,
            },
        )
    )
    assert returned["status"] == "returned"
    newer = accepted(
        post(
            student,
            url + "/submit",
            {"expected_lock_version": returned["lock_version"]},
        )
    )
    assert newer["number"] == 2
    old = accepted(student.get(f"/api/v1/ai-jobs/{old_id}"))
    assert old["historical_only"]
    assert old["annual_issues"][0]["student_note"] == note
    assert old["annual_issues"][0]["decision"]["opinion"] == opinion
    assert clients["student2"].get(f"/api/v1/ai-jobs/{old_id}").status_code == 404


def test_invalid_legacy_report_and_retry_are_technical(annual):
    app, clients, url, _, _, version = annual
    student, operator = clients["student1"], clients["operator"]
    factory, root = app.state.sessions, app.state.test_file_root
    with factory.begin() as session:
        session.delete(session.get(AnnualReview, version["version_id"]))
        frozen = session.get(Version, version["version_id"])
        frozen.snapshot = {**frozen.snapshot, "review_workflow": "simulation"}
        job = session.get(AIJob, version["ai_job_id"])
        job.input_pack = {**job.input_pack, "snapshot": frozen.snapshot}
        job.status = "succeeded"
        job.result = {"checks": []}

    assert accepted(student.get(url))["annual_review"]["state"] == "operations"
    assert _student_pending(student)["count"] == 0
    no_teacher_task(clients, url)
    queue = "/api/v1/annual-review/operations"
    assert clients["manager"].get(queue).status_code == 403
    assert operator.get(url).status_code == 404
    assert set(accepted(operator.get(queue))[0]) == {
        "job_id",
        "submission_id",
        "version_id",
        "attempts",
        "error",
        "finished_at",
    }
    retry = queue + "/" + version["ai_job_id"] + "/retry"
    response = accepted(post(operator, retry, {}, "recover-legacy-job"))
    assert response["id"] != version["ai_job_id"]
    assert accepted(post(operator, retry, {}, "recover-legacy-job")) == response
    assert post(operator, retry, {}).status_code == 409
    previous = accepted(student.get("/api/v1/ai-jobs/" + version["ai_job_id"]))
    assert previous["historical_only"] and previous["result"] == {"checks": []}

    def timeout(*_):
        raise httpx.ReadTimeout("synthetic timeout")

    assert run_ai(factory, root, timeout)
    assert accepted(student.get(url))["annual_review"]["state"] == "retrying"
    assert _student_pending(student)["count"] == 0
    assert accepted(operator.get(queue)) == []
    assert run_ai(factory, root, processor)
    drain(factory)
    assert (
        accepted(student.get(url))["effective_archive"]["version_id"]
        == version["version_id"]
    )
