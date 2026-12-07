"""Exercise worker delivery order through student, teacher and operator entry points."""

from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from app.db import AIJob, Archive, Decision
from app.materials.parsing import parse_file
from app.submissions import review
from app.worker import drain, process_exports, run_ai
from test_workflow import post, submitted

pytest_plugins = ["test_workflow"]


PROOFS = Path(__file__).resolve().parents[2] / "fixtures" / "paper-external-article"


def accepted(response):
    assert response.is_success, response.text
    return response.json()


def upload(client, url, name):
    return accepted(
        client.post(
            url + "/files",
            files={
                "file": (name, (PROOFS / name).read_bytes(), "application/pdf"),
            },
        )
    )["id"]


@pytest.fixture
def annual(env, monkeypatch):
    app, clients, ids = env
    monkeypatch.setenv("REVIEW_WORKFLOW", "agent")
    monkeypatch.setenv("AI_MODE", "innoagent")
    monkeypatch.setenv("AI_BASE_URL", "http://127.0.0.1:1")
    student = clients["student1"]
    task = accepted(
        post(
            clients["manager"],
            "/api/v1/cultivation-tasks",
            {
                "title": "年度材料作业时序验收",
                "period": "2026",
                "deadline": "2099-12-31T23:59:59+08:00",
                "student_ids": [ids["student1"]],
                "reviewer_id": ids["teacher"],
            },
        )
    )
    sid = accepted(
        post(student, "/api/v1/submissions", {"kind": "annual", "task_id": task["id"]})
    )["id"]
    url = "/api/v1/submissions/" + sid
    fid = upload(student, url, "proof-acceptance.pdf")
    form = {
        "title": "年度报告",
        "summary": "本年度提交合成论文，附通知书。",
        "plan": "继续验证研究方法。",
    }
    accepted(
        student.patch(
            url + "/draft",
            json={"expected_lock_version": 0, "form": form, "file_ids": [fid]},
        )
    )
    version = accepted(post(student, url + "/submit", {"expected_lock_version": 1}))
    return app, clients, url, fid, form, version


def test_unrecognized_reference_is_routed_to_student(annual, env):
    app, clients, url, _, _, v1 = annual
    student = clients["student1"]
    factory, root = app.state.sessions, app.state.test_file_root
    assert run_ai(factory, root, lambda *args: processor(*args, missing=True))
    # A submitted paper is selectable before its academic recognition is final.
    paper_id, _, _, paper_version = submitted(env)
    current = accepted(student.get(url))
    issue = current["annual_review"]["issues"][0]
    draft = current["versions"][0]["snapshot"]
    accepted(
        student.patch(
            url + "/draft",
            json={
                "expected_lock_version": current["lock_version"],
                "form": draft["form"],
                "file_ids": draft["file_ids"],
                "reference_ids": [paper_id],
            },
        )
    )
    updated = accepted(student.get(url))
    v2 = accepted(
        post(
            student,
            url + "/submit",
            {
                "expected_lock_version": updated["lock_version"],
                "supplement": {"issue_id": issue["id"], "note": "补充引用已提交的论文"},
            },
        )
    )
    # Leave the cited paper unrecognized and execute only the annual review.
    accepted(
        post(student, "/api/v1/ai-jobs/" + paper_version["ai_job_id"] + "/cancel", {})
    )
    assert run_ai(factory, root, processor)
    detail = accepted(student.get(url))
    review = detail["annual_review"]
    assert review["state"] == "needs_evidence" and not detail["effective_archive_id"]
    assert any(i["id"] == "REFERENCE_RECOGNITION" for i in review["issues"])
    version = next(v for v in detail["versions"] if v["id"] == v2["version_id"])
    (reference,) = version["snapshot"]["references"]
    assert reference["version_id"] == paper_version["version_id"]
    assert (
        reference["recognition"] == "unverified"
        and v2["version_id"] != v1["version_id"]
    )
    queue = accepted(clients["teacher"].get("/api/v1/review-queue"))
    assert all(q["submission_id"] != detail["id"] for q in queue)


def processor(pack, config, root, missing=False):
    # Inject the model conclusion only. Load and cite the actual frozen PDF.
    blocks, limitations = parse_file(pack["files"][0], root)
    assert blocks and not limitations
    block = blocks[0]
    evidence = {key: block[key] for key in ("file_id", "page_number", "paragraph_id")}
    evidence["quote"] = block["text"].splitlines()[0]
    checks = [
        dict(
            rule_id=r,
            conclusion="compliant",
            severity="info",
            explanation="本地校验通过",
        )
        for r in ("ATTACHMENT_READABILITY", "FORM_COMPLETENESS")
    ]
    checks.append(
        dict(
            rule_id="proof_present",
            conclusion="compliant",
            severity="info",
            explanation="已读取本次附件",
            evidence=[evidence],
        )
    )
    checks.append(
        dict(
            rule_id="submission_date",
            conclusion="unable_to_determine" if missing else "compliant",
            severity="blocking" if missing else "info",
            explanation="检验作业顺序的受控结论",
            evidence=[evidence],
            suggestion="请指明投稿日期所在位置" if missing else "",
            **({"issue_kind": "missing_evidence"} if missing else {}),
        )
    )
    return {
        "checks": checks,
        "blocks": blocks,
        "limitations": [],
        "automatic_approval": False,
    }


def no_teacher_task(clients, url):
    sid = url.rsplit("/", 1)[-1]
    queue = accepted(clients["teacher"].get("/api/v1/review-queue"))
    assert all(row["submission_id"] != sid for row in queue)
    warnings = accepted(clients["teacher"].get("/api/v1/warnings"))
    assert not any(w["source_id"] == sid and w["active"] for w in warnings)
    assert (
        accepted(clients["teacher"].get("/api/v1/workbench/summary"))["todos"][
            "pending"
        ]["count"]
        == 0
    )


def test_appeal_decision_leaves_other_issue_with_student(annual):
    app, clients, url, _, _, version = annual
    student, teacher = clients["student1"], clients["teacher"]
    factory, root = app.state.sessions, app.state.test_file_root

    def two_issues(pack, config, files):
        result = processor(pack, config, files, missing=True)
        result["checks"].append(
            {
                **result["checks"][-1],
                "rule_id": "contribution",
                "explanation": "请指出个人贡献的证明位置",
            }
        )
        return result

    assert run_ai(factory, root, two_issues)
    detail = accepted(student.get(url))
    base = {"version_id": version["version_id"], "issue_id": "submission_date"}
    accepted(
        post(
            student,
            url + "/annual-review/appeal",
            {
                **base,
                "expected_lock_version": detail["lock_version"],
                "note": "对投稿日期结论提出异议。",
            },
        )
    )
    detail = accepted(teacher.get(url))
    assert detail["annual_review"]["can_decide"]
    accepted(
        post(
            teacher,
            url + "/annual-review/decision",
            {
                **base,
                "expected_lock_version": detail["lock_version"],
                "outcome": "approved",
                "opinion": "已核对通知书，认可该项说明。",
            },
        )
    )
    detail = accepted(student.get(url))
    issues = {i["id"]: i for i in detail["annual_review"]["issues"]}
    assert detail["annual_review"]["state"] == "needs_evidence"
    assert (
        issues["submission_date"]["decision"]["opinion"]
        == "已核对通知书，认可该项说明。"
    )
    assert issues["contribution"]["state"] == "needs_evidence"
    assert not detail["effective_archive_id"]
    no_teacher_task(clients, url)


@pytest.mark.parametrize("independent_result", ["omitted", "limited"])
def test_supplement_rechecks_related_issue_and_preserves_independent_issue(
    annual, monkeypatch, independent_result
):
    app, clients, url, file_id, _, version = annual
    student = clients["student1"]
    factory, root = app.state.sessions, app.state.test_file_root

    def initial(pack, config, files):
        result = processor(pack, config, files, missing=True)
        result["checks"].extend(
            {
                **result["checks"][-1],
                "rule_id": rule,
                "explanation": explanation,
            }
            for rule, explanation in (
                ("paper_submission_declared", "请明确所申报的稿件"),
                ("contribution", "请补充个人贡献的证明"),
            )
        )
        return result

    assert run_ai(factory, root, initial)
    detail = accepted(student.get(url))
    accepted(
        post(
            student,
            url + "/annual-review/supplement",
            {
                "version_id": version["version_id"],
                "expected_lock_version": detail["lock_version"],
                "issue_id": "submission_date",
                "note": "本次申报对应选中的附件第 1 页。",
                "file_id": file_id,
                "page_number": 1,
            },
        )
    )

    def model(_config, _instruction, payload):
        (selection,) = payload["clarifications"]
        assert selection["file_id"] == file_id and selection["page_number"] == 1
        selected = selection["selected_source_ids"]
        assert selected == [
            source["source_id"]
            for source in payload["blocks"]
            if source["file_id"] == file_id and source["page_number"] == 1
        ]
        pending = {
            item["rule_id"]: item["explanation"]
            for item in payload["unresolved_checks"]
        }
        assert pending == {
            "paper_submission_declared": "请明确所申报的稿件",
            "contribution": "请补充个人贡献的证明",
        }
        matched = {
            "conclusion": "compliant",
            "severity": "info",
            "explanation": "已核对选定原件",
            "evidence": [{"source_id": selected[0]}],
        }
        checks = [
            {**matched, "rule_id": rule}
            for rule in ("submission_date", "paper_submission_declared")
        ]
        if independent_result == "limited":
            checks.append(
                {
                    **matched,
                    "rule_id": "contribution",
                    "explanation": "现有原件只列作者",
                    "limitations": ["未记录个人贡献"],
                }
            )
        return {"checks": checks}

    monkeypatch.setattr(review, "request_submission_review", model)
    assert run_ai(factory, root)
    detail = accepted(student.get(url))
    assert detail["current_version_id"] == version["version_id"]
    assert detail["annual_review"]["state"] == "needs_evidence"
    (remaining,) = detail["annual_review"]["issues"]
    assert remaining["id"] == "contribution"
    assert remaining["explanation"] == (
        "现有原件只列作者" if independent_result == "limited" else "请补充个人贡献的证明"
    )
    assert not detail["effective_archive_id"]
    no_teacher_task(clients, url)


def test_old_worker_returns_after_attachment_replacement(annual):
    app, clients, url, fid, form, v1 = annual
    student = clients["student1"]
    factory, root = app.state.sessions, app.state.test_file_root
    assert run_ai(factory, root, lambda *args: processor(*args, missing=True))
    first = accepted(student.get(url))
    assert first["annual_review"]["state"] == "needs_evidence"
    note = {
        "issue_id": first["annual_review"]["issues"][0]["id"],
        "note": "请核对通知书原文",
        "file_id": fid,
        "page_number": 1,
    }
    accepted(
        post(
            student,
            url + "/annual-review/supplement",
            {
                **note,
                "version_id": v1["version_id"],
                "expected_lock_version": first["lock_version"],
            },
        )
    )
    old_job = accepted(student.get(url))["annual_review"]["job_id"]
    replacement = {}

    def late_reply(pack, config, files):
        assert pack["version_id"] == v1["version_id"]
        fid2 = upload(student, url, "proof-article-page.pdf")
        row = accepted(student.get(url))
        accepted(
            student.patch(
                url + "/draft",
                json={
                    "expected_lock_version": row["lock_version"],
                    "form": form,
                    "file_ids": [fid2],
                },
            )
        )
        current = accepted(student.get(url))
        v2 = accepted(
            post(
                student,
                url + "/submit",
                {
                    "expected_lock_version": current["lock_version"],
                    "supplement": {**note, "file_id": fid2},
                },
            )
        )
        replacement.update(
            file_id=fid2, version=v2, before=accepted(student.get(url))["annual_review"]
        )
        return processor(pack, config, files)

    assert run_ai(factory, root, late_reply)
    assert replacement and replacement["version"]["number"] == 2
    after = accepted(student.get(url))
    assert after["annual_review"] == replacement["before"]
    assert not after["effective_archive_id"]
    no_teacher_task(clients, url)
    old = accepted(student.get("/api/v1/ai-jobs/" + old_job))
    assert old["status"] == "succeeded" and old["result"]["checks"]
    assert next(v for v in after["versions"] if v["id"] == v1["version_id"])[
        "snapshot"
    ]["file_ids"] == [fid]
    assert (
        student.get("/api/v1/files/" + fid + "/download").content
        == (PROOFS / "proof-acceptance.pdf").read_bytes()
    )
    assert run_ai(factory, root, processor)
    drain(factory)
    drain(factory)
    archived = accepted(student.get(url))["effective_archive"]
    assert archived["version_id"] == replacement["version"]["version_id"]
    ex = accepted(post(student, "/api/v1/exports", {"submission_ids": [after["id"]]}))
    process_exports(factory)
    entry = accepted(student.get("/api/v1/exports/" + ex["id"] + "/download"))[
        "records"
    ][0]
    assert entry["version_id"] == archived["version_id"]
    assert [f["file_id"] for f in entry["files"]] == [replacement["file_id"]]
    raw = student.get("/api/v1/files/" + entry["files"][0]["file_id"] + "/download")
    assert (
        raw.is_success
        and raw.content == (PROOFS / "proof-article-page.pdf").read_bytes()
    )
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Decision)) == 1
        assert session.scalar(select(func.count()).select_from(Archive)) == 1


def test_expired_lease_runs_same_job_twice_without_duplicate_effect(annual):
    app, clients, url, _, _, version = annual
    factory, root = app.state.sessions, app.state.test_file_root
    deliveries = []

    def reclaimed(pack, config, files):
        deliveries.append(pack["version_id"])
        return processor(pack, config, files)

    def original(pack, config, files):
        deliveries.append(pack["version_id"])
        with factory.begin() as session:
            job = session.get(AIJob, version["ai_job_id"])
            job.lease_until = "2000-01-01T00:00:00+00:00"
        assert run_ai(factory, root, reclaimed)
        drain(factory)
        return processor(pack, config, files, missing=True)

    assert run_ai(factory, root, original)
    assert deliveries == [version["version_id"]] * 2
    drain(factory)
    no_teacher_task(clients, url)
    detail = accepted(clients["student1"].get(url))
    assert detail["status"] == "archived"
    with factory() as session:
        job = session.get(AIJob, version["ai_job_id"])
        assert job.attempts == 2 and job.status == "succeeded"
        assert session.scalar(select(func.count()).select_from(Archive)) == 1
        assert session.scalar(select(func.count()).select_from(Decision)) == 1


@pytest.mark.parametrize("recover", [True, False], ids=["recovers", "exhausted"])
def test_worker_timeout_owner_and_final_effect(annual, recover):
    app, clients, url, _, _, version = annual
    factory, root = app.state.sessions, app.state.test_file_root
    student = clients["student1"]

    def timeout(*_):
        raise httpx.ReadTimeout("synthetic timeout")

    assert run_ai(factory, root, timeout)
    row = accepted(student.get(url))
    assert row["annual_review"]["state"] == "retrying"
    no_teacher_task(clients, url)
    if not recover:
        for _ in range(2):
            assert run_ai(factory, root, timeout)
        assert not run_ai(factory, root, timeout)
        assert accepted(student.get(url))["annual_review"]["state"] == "operations"
        no_teacher_task(clients, url)
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(Archive)) == 0
        incidents = accepted(
            clients["operator"].get("/api/v1/annual-review/operations")
        )
        assert any(x["job_id"] == version["ai_job_id"] for x in incidents)
        accepted(
            post(
                clients["operator"],
                "/api/v1/annual-review/operations/" + version["ai_job_id"] + "/retry",
                {},
            )
        )
    assert run_ai(factory, root, processor)
    assert not run_ai(factory, root, processor)
    drain(factory)
    drain(factory)
    row = accepted(student.get(url))
    assert row["effective_archive"]["version_id"] == version["version_id"]
    assert row["status"] == "archived"
    no_teacher_task(clients, url)
    with factory() as session:
        assert (
            session.get(AIJob, version["ai_job_id"]).version_id == version["version_id"]
        )
        assert session.scalar(select(func.count()).select_from(Archive)) == 1
        assert session.scalar(select(func.count()).select_from(Decision)) == 1
