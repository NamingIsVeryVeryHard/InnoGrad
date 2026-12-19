"""All fixtures are synthetic. No real student records or model endpoints."""
from typing import Any
import csv
import io
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from test_workflow import post
from app.assessments.rules import score_scholarship, SCORE_FIELDS
from app.assessments.annual import DIMENSIONS, PROFILES, annual_requirements, score_annual
from app.submissions.review import assess
from app.db import Supervision, Version
from app.worker import drain, run_ai
from app.db import AIJob
from app.db import Task


def scholarship(**overrides: Any) -> dict[str, Any]:
    return {"title": "合成奖学金申报", "summary": "仅用于集成测试", **overrides}


def midterm():
    return {"title": "合成中期报告", "summary": "完成模型设计和实验", "plan": "完成论文与系统", "grade_stage": "博士二年级"}


def paper(**overrides):
    return {"title": "Synthetic Paper", "grade": "CCF-A", "status": "accepted", "role": "first", "affiliation": "ecnu", **overrides}


def make_task(env: Any, kind: str, students: tuple[str, ...] = ("student1", "student2"), **extra: Any) -> str:
    _, clients, ids = env
    response = post(clients["manager"], "/api/v1/cultivation-tasks", {
        "title": "合成评审任务", "period": "2026-2027", "deadline": "2099-12-31T23:59:59+08:00",
        "reviewer_id": ids["teacher"], "student_ids": [ids[name] for name in students],
        "rule_id": kind+"-1", **extra})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def submit(
    env: Any, task_id: str, kind: str, name: str = "student1",
    form: dict[str, Any] | None = None, reference_ids: tuple[str, ...] | list[str] = (),
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    client = env[1][name]
    created = post(client, "/api/v1/submissions", {"kind": kind, "task_id": task_id})
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    f = client.post(f"/api/v1/submissions/{sid}/files", files={"file": ("synthetic.pdf", b"%PDF-1.7 test fixture", "application/pdf")})
    assert f.status_code == 201
    draft: dict[str, Any] = {"form": form or (scholarship() if kind == "scholarship" else midterm()),
             "file_ids": [f.json()["id"]], "reference_ids": list(reference_ids), "expected_lock_version": 0}
    assert client.patch(f"/api/v1/submissions/{sid}/draft", json=draft).status_code == 200
    result = post(client, f"/api/v1/submissions/{sid}/submit", {"expected_lock_version": 1})
    assert result.status_code == 202, result.text
    return sid, result.json(), draft


def confirm_body(version: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    return {"version_id": version["version_id"], "expected_lock_version": version["lock_version"],
            "outcome": "approved", "note": "已对照原件核定（合成测试）",
            "scores": {k: 0 for k in SCORE_FIELDS}, **overrides}


def facts(**overrides: Any) -> list[dict[str, Any]]:
    return [{"name": name, "claim_present": True, "observed_present": True,
             "goal_count": 2, "grade_known": True, "action_count": 3,
             "target_status": "达标", "basis": "合成事实", **overrides} for name in DIMENSIONS]


def test_scholarship_caps_status_cofirst_and_deduplication():
    result = score_scholarship(scholarship(papers=[paper(), paper(title=" synthetic-paper "),
        paper(title="B", role="cofirst", cofirst_count=2), paper(title="C", status="revision"),
        paper(title="D", affiliation="other"), paper(title="E", paper_type="findings")]))
    assert [p["score"] for p in result["papers"]] == [12, 0, 9, 0, 0, 8]
    assert result["scores"]["papers"] == 28
    assert result["total"] == 28
    assert all(v == 0 for k,v in result["scores"].items() if k != "papers")


def test_competition_and_patents_are_independent_and_capped():
    result = score_scholarship(scholarship(patent_preliminary=3, patent_application_only=2,
        competitions=[{"name": "合成团队赛", "level": "national", "award": "first", "role": "member", "team_size": 3}],
        student_service="班长；志愿服务"))
    assert result["scores"]["patents"] == 6
    assert result["scores"]["competitions"] == 2
    assert result["scores"]["student_work"] == 3
    assert result["scores"]["social_service"] == 1
    assert result["groups"]["organized_research"] == 0


def test_top_journal_tiers_and_removed_programming_role():
    result = score_scholarship(scholarship(papers=[
        paper(title="CNS", grade="Nature/Science/Cell"),
        paper(title="Sub", grade="Nature子刊"),
        paper(title="A", grade="CCF-A"),
    ]))
    assert [p["score"] for p in result["papers"]] == [24, 18, 12]
    assert result["scores"]["papers"] == 28
    with pytest.raises(Exception):
        score_scholarship(scholarship(competitions=[
            {"name": "旧角色", "level": "national", "award": "first", "role": "programming"}
        ]))


@pytest.mark.parametrize("profile", PROFILES)
def test_annual_rule_reused_and_missing_plan_cap(profile):
    rules = annual_requirements(profile)
    result = score_annual(facts(), rules)
    assert sum(rules["weights"].values()) == 100
    assert len(result["dimensions"]) == 8
    assert result["dimensions"][1]["information"] == 40
    assert result["dimensions"][1]["target"] == 60
    assert result["dimensions"][1]["score"] == 79
    assert score_annual(facts(), annual_requirements(profile, 30))["total"] == 100


def test_no_automatic_assessment_approval():
    job = SimpleNamespace(input_pack={"snapshot": {"requirements": {"review_policy": "assessment_manual"}}})
    assert assess(job)[0] == "exception"


def test_assessment_failure_retains_materials_and_exposes_failed_status(app_env):
    task = make_task(app_env, "midterm")
    sid, submitted, _ = submit(app_env, task, "midterm")
    job_id = submitted["ai_job_id"]
    def failed_score(pack, config, root):
        return {"automatic_approval": False, "checks": [], "ocr_pages": [{"page_number": 1}],
                "assessment_error": "模型响应超时", "blocks": [{"text": "合成材料"}]}
    assert run_ai(app_env[0].state.sessions, processor=failed_score)
    response = app_env[1]["student1"].get(f"/api/v1/submissions/{sid}/assessment").json()
    assert response["agent"]["status"] == "failed"
    assert response["agent"]["progress"]["stage"] == "scoring_failed"
    assert response["suggestion"]["total"] is None
    with app_env[0].state.sessions.begin() as session:
        job = session.get(AIJob, job_id)
        assert job.result["blocks"] and job.result["ocr_pages"]
        job.status = "succeeded"  # Compatibility with jobs created before this fix.
    assert app_env[1]["teacher"].get(f"/api/v1/submissions/{sid}/assessment").json()["agent"]["status"] == "failed"
    assert app_env[1]["student1"].get(f"/api/v1/ai-jobs/{job_id}").json()["status"] == "failed"


def test_assessment_displays_frozen_rules(app_env):
    task_id = make_task(app_env, "midterm")
    sid, _, _ = submit(app_env, task_id, "midterm")
    url = f"/api/v1/submissions/{sid}/assessment"
    frozen = app_env[1]["teacher"].get(url).json()["rules"]
    with app_env[0].state.sessions.begin() as session:
        task = session.get(Task, task_id)
        task.requirements = annual_requirements("graduation-stage")
    assert app_env[1]["teacher"].get(url).json()["rules"] == frozen


def test_repeated_assessment_request_reuses_active_job(app_env):
    task = make_task(app_env, "midterm")
    sid, submitted, _ = submit(app_env, task, "midterm")
    client = app_env[1]["student1"]
    url = f"/api/v1/submissions/{sid}"
    before = client.get(url).json()["lock_version"]
    for _ in range(2):
        response = post(client, url + "/ai-jobs", {"version_id": submitted["version_id"]})
        assert response.status_code == 202 and response.json()["id"] == submitted["ai_job_id"]
    assert client.get(url).json()["lock_version"] == before


def test_task_binding_and_permission(app_env):
    tid = make_task(app_env, "scholarship", students=("student1",))
    c = app_env[1]
    assert post(c["student2"], "/api/v1/submissions", {"kind":"scholarship", "task_id":tid}).status_code == 404
    assert post(c["student1"], "/api/v1/submissions", {"kind":"annual", "task_id":tid}).status_code == 422
    assert post(c["student1"], "/api/v1/submissions", {"kind":"scholarship"}).status_code == 404
    assert c["student2"].get(f"/api/v1/assessment-tasks/{tid}/results").status_code == 404
    assert c["operator"].get(f"/api/v1/assessment-tasks/{tid}/export").status_code == 404


def test_scholarship_workflow_rank_export_and_archive(app_env):
    app, c, _ = app_env
    tid = make_task(app_env, "scholarship")
    sid, version, _ = submit(app_env, tid, "scholarship", form=scholarship(papers=[paper()]))
    url = f"/api/v1/submissions/{sid}/assessment"
    suggestion = c["teacher"].get(url).json()
    assert suggestion["suggestion"]["total"] == 12
    assert suggestion["can_review"] is True
    assert c["student2"].get(url).status_code == 404
    body = confirm_body(version, scores={**{k:0 for k in SCORE_FIELDS}, "papers":12})
    assert post(c["student1"],url,body).status_code == 403
    assert post(c["manager"],url,body).status_code == 403
    assert post(c["teacher"],url,{**body,"scores":{**body["scores"],"papers":29}}).status_code == 422
    done = post(c["teacher"],url,body,key="stable-assessment")
    assert done.status_code == 200, done.text
    assert post(c["teacher"],url,body,key="stable-assessment").json()["id"] == done.json()["id"]
    assert post(c["teacher"],url,body).status_code == 409
    drain(app.state.sessions)
    raw = c["student1"].get(f"/api/v1/submissions/{sid}").json()
    assert raw["status"] == "archived" and raw["effective_archive"]
    result = c["manager"].get(f"/api/v1/assessment-tasks/{tid}/results").json()
    assert result["rows"][0]["total"] == 12 and result["rows"][0]["rank"] == 1
    assert result["rows"][1]["total"] is None
    own = c["student1"].get(f"/api/v1/assessment-tasks/{tid}/results").json()
    assert len(own["rows"]) == 1 and own["rows"][0]["rank"] is None
    exported = c["manager"].get(f"/api/v1/assessment-tasks/{tid}/export")
    rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert len(rows) == 3 and "论文" in rows[0] and "总分100" in rows[0]
    assert "12.0" in rows[1]


def test_midterm_eight_components_and_annual_threshold(app_env):
    app, c, _ = app_env
    tid = make_task(app_env, "midterm", assessment_profile="early-stage")
    sid, v, _ = submit(app_env, tid, "midterm")
    url = f"/api/v1/submissions/{sid}/assessment"
    data = c["teacher"].get(url).json()
    assert data["suggestion"]["total"] is None
    assert len(data["suggestion"]["dimensions"]) == 8
    dims = [{"name": n, "information":40, "target":60, "basis":"已对照报告与培养要求核定"} for n in DIMENSIONS]
    body = confirm_body(v, scores={}, dimensions=dims)
    assert post(c["teacher"],url,{**body,"dimensions":dims[:-1]}).status_code == 422
    done = post(c["teacher"],url,body)
    assert done.status_code == 200, done.text
    assert done.json()["conclusion"] == "passed"
    assert done.json()["result"]["total"] == 96
    drain(app.state.sessions)
    assert c["student1"].get(f"/api/v1/submissions/{sid}").json()["status"] == "archived"


def test_return_new_version_and_stale_results(app_env):
    _, c, _ = app_env
    tid = make_task(app_env, "scholarship")
    sid, v, draft = submit(app_env, tid, "scholarship")
    url = f"/api/v1/submissions/{sid}"
    returned = post(c["teacher"],url+"/assessment",confirm_body(v,outcome="returned",scores={}))
    assert returned.status_code == 200, returned.text
    draft["expected_lock_version"] = returned.json()["lock_version"]
    saved = c["student1"].patch(url+"/draft",json=draft)
    second = post(c["student1"],url+"/submit",{"expected_lock_version":saved.json()["lock_version"]})
    assert second.status_code == 202, second.text
    assert post(c["teacher"],url+"/assessment",confirm_body(v)).status_code == 409
    data = c["teacher"].get(url+"/assessment").json()
    assert data["version_id"] != data["history"][0]["version_id"]
    decision = {"version_id": second.json()["version_id"], "expected_lock_version": second.json()["lock_version"],
                "outcome": "approved", "opinion": "绕过评分"}
    for role in ("teacher", "manager", "student1"):
        assert post(c[role], url + "/decision", decision).status_code == 409


def test_rule_snapshot_is_frozen_and_revocation_blocks_export(app_env):
    app,c,ids = app_env
    tid = make_task(app_env,"midterm",required_credits=32)
    sid,v,_ = submit(app_env,tid,"midterm")
    with app.state.sessions.begin() as session:
        snap = session.get(Version,v["version_id"]).snapshot
        assert snap["requirements"]["targets"]["required_credits"] == 32
        relation = session.scalar(select(Supervision).where(Supervision.teacher_id == ids["teacher"],Supervision.student_id == ids["student1"]))
        relation.valid_to = "2000-01-01T00:00:00+00:00"
    assert c["teacher"].get(f"/api/v1/submissions/{sid}/assessment").status_code == 404
    rows = c["teacher"].get(f"/api/v1/assessment-tasks/{tid}/results").json()["rows"]
    assert all(r["student_id"] != ids["student1"] for r in rows)


def test_agent_scholarship_does_not_fill_empty_columns(monkeypatch):
    from app.assessments import agent as assessment_agent
    monkeypatch.setattr(assessment_agent,"request_structured",lambda *a: {
        "strategy":12,"contribution":12,"importance":10,"completion":6,
        "student_work":8,"social_service":4,"application":8,"research_reason":"fake","service_reason":"fake"})
    result = assessment_agent.suggest({"snapshot":{"requirements":{"kind":"scholarship"},"form":{
        **scholarship(),"research_application":"","student_service":""}}},{},[])
    assert result["total"] == 0


def test_agent_facts_without_citations_rejected(monkeypatch):
    from app.assessments import agent as assessment_agent
    monkeypatch.setattr(assessment_agent,"request_structured",lambda *a:{"dimensions":facts(),"ai_writing_note":"不作确定判定"})
    with pytest.raises(ValueError,match="原文引用"):
        assessment_agent.suggest({"snapshot":{"requirements":annual_requirements(),"form":midterm()}},{},[{"file_id":"f","page_number":1,"paragraph_id":None,"text":"synthetic"}])
