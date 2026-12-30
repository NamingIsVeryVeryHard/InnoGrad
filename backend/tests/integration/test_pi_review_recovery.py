"""Exercise frozen paper submissions and failures through the real worker."""

import json
from pathlib import Path
from threading import Event
from typing import cast
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker
from test_assessments import make_task, submit
from test_attachment_analysis import AppEnv, ReviewWorker, submit_paper, upload_document

from app import worker
from app.assessments.annual import DIMENSIONS
from app.db import AIJob, Submission
from app.harness.contracts import PlannerUnavailableError
from app.seed_scenarios import docx_bytes
from app.submissions.attachment_analysis import run_analysis

SECRET = "private-synthetic-model-data"
ANSWER = json.dumps(
    {
        "checks": [
            {
                "rule_id": "title",
                "explanation": "题名一致",
                "severity": "info",
                "conclusion": "compliant",
                "evidence": [{"source_id": "S1"}],
            }
        ]
    }
)


@pytest.fixture
def paper(app_env: AppEnv, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("AI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AI_MODEL", "review")
    monkeypatch.setenv("AI_API", "openai-completions")
    monkeypatch.setenv("AI_API_KEY", SECRET)
    owner = app_env[1]["student1"]
    url, file_id = upload_document(
        app_env, "paper.docx", docx_bytes("手动填写的论文题目", {})
    )
    _, job = submit_paper(owner, url, file_id)
    return url, job


def attempt(env: AppEnv) -> bool:
    app = env[0]
    return cast(ReviewWorker, worker).run_ai(
        app.state.sessions, Path(app.state.file_root)
    )


def expire(env: AppEnv, job: str) -> None:
    sessions: sessionmaker[Session] = env[0].state.sessions
    with sessions.begin() as session:
        row = session.get_one(AIJob, job)
        row.lease_until = "2000-01-01T00:00:00+00:00"


@pytest.fixture
def pi_assessment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("AI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AI_MODEL", "review")
    monkeypatch.setenv("AI_API_KEY", SECRET)
    for field in ("BASE_URL", "NAME", "API_KEY"):
        monkeypatch.delenv(f"ASSESSMENT_MODEL_{field}", raising=False)


@pytest.mark.parametrize("kind", ["scholarship", "midterm"])
def test_pi_assessment_repairs_citations_in_the_worker(
    app_env: AppEnv, pi_assessment: None, kind: str
) -> None:
    text = "本人主持智能教育项目，系统已上线。"
    form = {"title": "专项评审", "summary": text}
    if kind == "scholarship":
        form["research_application"] = text
        form["student_service"] = "服务栏目单独核算"
        answer = {
            "strategy": 8,
            "contribution": 10,
            "importance": 3,
            "completion": 5,
            "application": 5,
            "research_reason": "本人主持，系统已上线。",
            "research_source_ids": ["B0001"],
        }
    else:
        form["plan"] = "继续系统测试"
        answer = {
            "dimensions": [
                {
                    "name": name,
                    "claim_present": name == "实践落地",
                    "observed_present": name == "实践落地",
                    "target_status": "待核验",
                    "basis": "系统已上线" if name == "实践落地" else "缺少记录",
                    "source_ids": ["B0001"] if name == "实践落地" else [],
                }
                for name in DIMENSIONS
            ],
            "ai_writing_note": "无法判断",
        }
    task = make_task(app_env, kind)
    sid, receipt, draft = submit(app_env, task, kind, form=form)
    block = {
        "file_id": draft["file_ids"][0],
        "page_number": 2,
        "paragraph_id": None,
        "text": text,
    }
    valid = json.dumps(answer)
    with (
        patch("app.submissions.review.parse_file", return_value=([block], [])),
        patch(
            "app.harness.runtime.run_agent",
            side_effect=[valid.replace("B0001", "B9999"), valid],
        ) as model,
    ):
        assert attempt(app_env)
    assert model.call_count == 2
    payload = json.loads(model.call_args.kwargs["prompt"])
    assert "repair" in payload
    if kind == "scholarship":
        assert "student_service" not in payload
        assert set(payload["output_schema"]["properties"]) == set(answer)
        assert "服务栏目单独核算" not in model.call_args.kwargs["prompt"]
    response = app_env[1]["teacher"].get(f"/api/v1/submissions/{sid}/assessment")
    assert SECRET not in response.text
    data = response.json()
    assert data["agent"]["id"] == receipt["ai_job_id"]
    assert data["agent"]["status"] == "succeeded"
    assert data["can_review"] and data["current_review"] is None
    result = data["suggestion"]
    assert result["mode"] == "pi" and result["repaired"]
    assert result["citation_index"]["B0001"]["page_number"] == 2
    assert result["evidence"][0]["quote"] == text


def test_expired_assessment_cannot_publish_progress_or_score(
    app_env: AppEnv, pi_assessment: None, caplog: pytest.LogCaptureFixture
) -> None:
    task = make_task(app_env, "midterm")
    _, receipt, _ = submit(app_env, task, "midterm")
    job_id = receipt["ai_job_id"]
    client = app_env[1]["teacher"]
    endpoint = f"/api/v1/ai-jobs/{job_id}"
    caplog.set_level("INFO", logger="app.review_trace")

    def late_score(*_args: object, **_kwargs: object) -> dict[str, object]:
        expire(app_env, job_id)
        return {"automatic_approval": False, "checks": [], "total": 99}

    with patch("app.worker.analyze", side_effect=late_score):
        assert attempt(app_env)
    job = client.get(endpoint).raise_for_status().json()
    assert job["status"] == "running" and "total" not in job["result"]
    assert job["result"]["progress"]["stage"] == "parsing"
    assert job_id in caplog.text and '"outcome": "lease_lost"' in caplog.text
    with patch(
        "app.worker.analyze",
        return_value={"automatic_approval": False, "checks": [], "total": 42},
    ):
        assert attempt(app_env)
    job = client.get(endpoint).raise_for_status().json()
    assert job["status"] == "succeeded" and job["attempts"] == 2
    assert job["result"]["total"] == 42
    assert not attempt(app_env)


def test_pi_assessment_service_error_keeps_teacher_review_available(
    app_env: AppEnv, pi_assessment: None
) -> None:
    task = make_task(app_env, "scholarship")
    sid, _, _ = submit(app_env, task, "scholarship")
    with (
        patch("app.submissions.review.parse_file", return_value=([], [])),
        patch(
            "app.harness.runtime.run_agent", side_effect=PlannerUnavailableError(SECRET)
        ),
    ):
        assert attempt(app_env)
    response = app_env[1]["teacher"].get(f"/api/v1/submissions/{sid}/assessment")
    assert SECRET not in response.text
    data = response.json()
    assert data["agent"]["status"] == "failed"
    assert "暂时不可用" in data["agent"]["assessment_error"]
    assert data["can_review"] and data["current_review"] is None
    assert data["suggestion"]["source"] == "rules"


@pytest.mark.parametrize("restored", [True, False])
def test_incompatible_worker_does_not_consume_attempt(
    app_env: AppEnv,
    paper: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    restored: bool,
) -> None:
    url, job = paper
    client = app_env[1]["student1"]
    endpoint = "/api/v1/ai-jobs/" + job
    monkeypatch.setenv("AI_API", "openai-responses")
    with patch("app.harness.runtime.run_agent", return_value=ANSWER) as model:
        assert not attempt(app_env)
        assert not attempt(app_env)
        queued = client.get(endpoint).json()
        assert queued["status"] == "queued" and queued["attempts"] == 0
        model.assert_not_called()
        if restored:
            monkeypatch.setenv("AI_API", "openai-completions")
        else:
            expire(app_env, job)
        assert attempt(app_env)
        assert model.call_count == int(restored)
    result = client.get(endpoint).json()
    assert result["input_hash"] == queued["input_hash"]
    assert result["status"] == ("succeeded" if restored else "failed")
    if not restored:
        assert "配置" in result["error"] and result["institution_required"]
    assert client.get(url).json()["decisions"] == []
    assert job in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize(
    ("failure", "code", "calls"),
    [
        (TimeoutError(SECRET), "timeout", 1),
        (PlannerUnavailableError(SECRET), "service_unavailable", 2),
        ("{" + SECRET, "invalid_json", 2),
        (json.dumps({"checks": SECRET}), "schema", 1),
        (RuntimeError(SECRET), "internal", 1),
    ],
)
def test_technical_failure_is_private_and_does_not_return_submission(
    app_env: AppEnv,
    paper: tuple[str, str],
    caplog: pytest.LogCaptureFixture,
    failure: str | Exception,
    code: str,
    calls: int,
) -> None:
    url, job = paper
    client = app_env[1]["student1"]
    model = Mock(side_effect=[failure, failure])
    with patch("app.harness.runtime.run_agent", model):
        assert attempt(app_env)
        assert not attempt(app_env)
    assert model.call_count == calls
    result = client.get("/api/v1/ai-jobs/" + job).json()
    assert result["attempts"] == 1 and result["status"] == "failed"
    assert result["institution_required"] and not result["student_action_required"]
    assert SECRET not in caplog.text + json.dumps(result)
    assert code in caplog.text and job in caplog.text
    submission = client.get(url).json()
    assert submission["status"] == "pending_review" and not submission["decisions"]


def test_reclaimed_job_fences_late_reply(
    app_env: AppEnv, paper: tuple[str, str]
) -> None:
    url, job = paper
    client = app_env[1]["student1"]

    def interrupted(_runtime: object, **_kwargs: object) -> str:
        expire(app_env, job)
        with patch("app.harness.runtime.run_agent", return_value=ANSWER):
            assert attempt(app_env)
        return ANSWER.replace("compliant", "non_compliant")

    with patch("app.harness.runtime.run_agent", side_effect=interrupted):
        assert attempt(app_env)
    result = client.get("/api/v1/ai-jobs/" + job).json()
    assert result["attempts"] == 2 and result["status"] == "succeeded"
    assert result["result"]["checks"][1]["conclusion"] == "compliant"
    assert not client.get(url).json()["decisions"]
    assert not attempt(app_env)


@pytest.mark.parametrize(
    "target", ["app.worker.run_ai", "app.submissions.attachment_analysis.run_analysis"]
)
def test_once_fails_without_exposing_exception_input(
    target: str, app_env: AppEnv, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        patch("sys.argv", ["worker", "--once"]),
        patch("app.worker.connect", return_value=(None, app_env[0].state.sessions)),
        patch(target, side_effect=RuntimeError(SECRET)),
        pytest.raises(SystemExit) as exit_info,
    ):
        worker.main()
    assert exit_info.value.code == 1 and exit_info.value.__suppress_context__
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("listing", [False, True])
def test_read_during_decision_uses_one_snapshot(
    app_env: AppEnv, paper: tuple[str, str], listing: bool
) -> None:
    url, _ = paper
    client = app_env[1]["student1"]

    def finish_review(_submission: Submission, _context: object) -> None:
        with patch(
            "app.harness.runtime.run_agent",
            return_value=ANSWER.replace("compliant", "non_compliant"),
        ):
            assert attempt(app_env)

    event.listen(Submission, "load", finish_review, once=True)
    try:
        data = client.get("/api/v1/submissions" if listing else url).json()
    finally:
        event.remove(Submission, "load", finish_review)
    reading = data[0] if listing else data
    assert reading["status"] == "pending_review"
    assert reading["ai_jobs"][0]["status"] == "queued"
    assert reading["decisions"] == []
    updated = client.get(url).json()
    assert updated["status"] == "returned"
    assert updated["ai_jobs"][0]["status"] == "succeeded"
    assert len(updated["decisions"]) == 1


def test_failed_transaction_has_no_partial_decision(
    app_env: AppEnv, paper: tuple[str, str]
) -> None:
    url, job = paper
    client = app_env[1]["student1"]
    with patch(
        "app.harness.runtime.run_agent",
        return_value=ANSWER.replace("compliant", "non_compliant"),
    ):
        with (
            patch(
                "app.submissions.commands.record_review_notification",
                side_effect=RuntimeError(SECRET),
            ),
            pytest.raises(RuntimeError),
        ):
            attempt(app_env)
        assert client.get(url).json()["decisions"] == []
        expire(app_env, job)
        assert attempt(app_env)
        assert not attempt(app_env)
    submission = client.get(url).json()
    assert submission["status"] == "returned" and len(submission["decisions"]) == 1


def test_unverified_source_blocks_student_action(
    app_env: AppEnv, paper: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    url, job = paper
    client = app_env[1]["student1"]
    response = ANSWER.replace("compliant", "non_compliant").replace("S1", "S999")
    with patch("app.harness.runtime.run_agent", return_value=response):
        assert attempt(app_env)
    result = client.get("/api/v1/ai-jobs/" + job).json()
    check = result["result"]["checks"][1]
    assert check["conclusion"] == "unable_to_determine" and not check["evidence"]
    assert result["institution_required"] and not result["student_action_required"]
    assert not client.get(url).json()["decisions"]
    assert '"code": "evidence"' in caplog.text


def test_live_worker_isolates_slow_review_and_recovers_intake(
    app_env: AppEnv, caplog: pytest.LogCaptureFixture
) -> None:
    app, clients, _ = app_env
    _, file_id = upload_document(app_env, "paper.docx", docx_bytes("标题", {}))
    reviewing = Event()
    release = Event()
    analyzed = Event()
    recovered = Event()
    failed = Event()

    def slow_review(_factory: object) -> bool:
        reviewing.set()
        release.wait(10)
        return False

    def draft(factory: sessionmaker[Session]) -> bool:
        if reviewing.wait(5) and run_analysis(factory, app.state.file_root):
            analyzed.set()
        return False

    def intake(_factory: object) -> bool:
        if not failed.is_set():
            failed.set()
            raise RuntimeError(SECRET)
        recovered.set()
        return False

    def check_progress(_seconds: float) -> None:
        try:
            assert analyzed.wait(5)
            assert recovered.wait(5)
            response = clients["student1"].get(f"/api/v1/files/{file_id}/analysis")
            assert response.json()["status"] == "ready"
        finally:
            release.set()
        raise KeyboardInterrupt

    with (
        patch("sys.argv", ["worker"]),
        patch("app.worker.connect", return_value=(None, app.state.sessions)),
        patch("app.worker.run_ai", side_effect=slow_review) as review,
        patch("app.worker.run_intake", side_effect=intake),
        patch("app.submissions.attachment_analysis.run_analysis", side_effect=draft),
        patch("app.worker.time") as clock,
        pytest.raises(KeyboardInterrupt),
    ):
        clock.sleep.side_effect = check_progress
        worker.main()
    review.assert_called_once()
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("intake_only", [False, True])
def test_once_counts_one_attempt_per_queue(
    app_env: AppEnv, intake_only: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["worker", "--once"]
    if intake_only:
        args.append("--intake-only")
    with (
        patch("sys.argv", args),
        patch("app.worker.connect", return_value=(None, app_env[0].state.sessions)),
        patch("app.worker.run_ai", return_value=True) as review,
        patch("app.worker.run_intake", return_value=True) as intake,
        patch(
            "app.submissions.attachment_analysis.run_analysis", return_value=True
        ) as draft,
    ):
        worker.main()
    intake.assert_called_once()
    assert review.call_count == draft.call_count == int(not intake_only)
    expected = "1 intake jobs" if intake_only else "3 jobs/events"
    assert f"Processed {expected}" in capsys.readouterr().out


@pytest.mark.parametrize("conflict", [True, False])
def test_paper_doi_is_checked_when_model_cannot_check_optional_link(
    app_env: AppEnv, monkeypatch: pytest.MonkeyPatch, conflict: bool
) -> None:
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("REVIEW_WORKFLOW", "agent")
    monkeypatch.setenv("AI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AI_MODEL", "review")
    monkeypatch.setenv("AI_API_KEY", SECRET)
    owner = app_env[1]["student1"]
    url, fid = upload_document(
        app_env, "paper.docx", docx_bytes("Example", {"DOI": "10.1234/example"})
    )
    form = {
        "title": "Example",
        "publication_status": "published",
        "authors": "张三",
        "author_order": 1,
        "author_identity": "first_author",
        "contribution": "实验设计",
        "doi": "10.1234/other" if conflict else "10.1234/example",
    }
    owner.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": form,
            "file_ids": [fid],
            "file_roles": {fid: "paper_fulltext"},
        },
    ).raise_for_status()
    response = owner.post(
        url + "/submit",
        headers={"Idempotency-Key": fid},
        json={"expected_lock_version": 1},
    )
    response.raise_for_status()
    answer = json.loads(ANSWER)
    answer["checks"].append(
        {
            "rule_id": "article_url",
            "conclusion": "unable_to_determine",
            "severity": "info",
            "explanation": "未填文章链接",
            "limitations": ["无法核对可选链接"],
        }
    )
    with patch("app.harness.runtime.run_agent", return_value=json.dumps(answer)):
        assert attempt(app_env)
    detail = owner.get(url).json()
    (decision,) = detail["decisions"]
    assert decision["outcome"] == ("returned" if conflict else "approved")
    assert response.json()["ai_job_id"] not in decision["opinion"]
    assert "PAPER_LOCAL" not in decision["opinion"]
    checks = owner.get("/api/v1/ai-jobs/" + response.json()["ai_job_id"]).json()[
        "result"
    ]["checks"]
    (doi,) = (check for check in checks if check["rule_id"] == "PAPER_LOCAL_DOI")
    (link,) = (check for check in checks if check["rule_id"] == "article_url")
    assert link["conclusion"] == (
        "unable_to_determine" if conflict else "not_applicable"
    )
    assert "10.1234/example" in doi["evidence"][0]["quote"]
    assert doi["conclusion"] == ("non_compliant" if conflict else "compliant")


@pytest.mark.parametrize(
    ("responses", "success"),
    [
        ([PlannerUnavailableError(SECRET), PlannerUnavailableError(SECRET)], False),
        ([json.dumps({"checks": SECRET}), ANSWER], True),
        ([json.dumps({"checks": SECRET}), "{"], False),
        (["{", json.dumps({"checks": SECRET})], False),
    ],
)
def test_pi_annual_has_one_retry_budget(
    app_env: AppEnv,
    monkeypatch: pytest.MonkeyPatch,
    responses: list[object],
    success: bool,
) -> None:
    monkeypatch.setenv("AI_MODE", "pi")
    monkeypatch.setenv("REVIEW_WORKFLOW", "agent")
    monkeypatch.setenv("AI_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("AI_MODEL", "review")
    monkeypatch.setenv("AI_API_KEY", SECRET)
    task = make_task(app_env, "annual")
    sid, receipt, draft = submit(app_env, task, "annual", form={"summary": "完成研究"})
    blocks = [
        {
            "file_id": draft["file_ids"][0],
            "page_number": 1,
            "paragraph_id": None,
            "text": "年度研究总结",
        }
    ]
    with (
        patch("app.submissions.review.parse_file", return_value=(blocks, [])),
        patch("app.harness.runtime.run_agent", side_effect=responses) as model,
    ):
        assert attempt(app_env)
        assert not attempt(app_env)
    assert model.call_count == 2
    owner = app_env[1]["student1"]
    job = owner.get("/api/v1/ai-jobs/" + receipt["ai_job_id"]).json()
    assert SECRET not in model.call_args.kwargs["prompt"]
    assert job["attempts"] == 1
    if success:
        assert job["status"] == "succeeded"
        return
    assert job["status"] == "failed"
    detail = owner.get("/api/v1/submissions/" + sid).json()
    assert detail["annual_review"]["state"] == "operations"
    assert not detail["decisions"]
