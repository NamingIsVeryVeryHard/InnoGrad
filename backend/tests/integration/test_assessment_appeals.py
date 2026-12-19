import csv
import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import cast

from httpx import Client, Response
from test_task_references import Form, assessments
from test_teacher_agent_conversations import AppEnv
from test_teacher_agent_conversations import post_json as post

from app import worker
from app.assessments.annual import DIMENSIONS
from app.assessments.rules import SCORE_FIELDS


def scores(papers: int) -> dict[str, int]:
    return {**dict.fromkeys(SCORE_FIELDS, 0), "papers": papers}


def dimensions(target: int) -> list[Form]:
    return [
        {
            "name": name,
            "information": 40,
            "target": target,
            "basis": "已核对报告和培养要求",
        }
        for name in DIMENSIONS
    ]


def grade(
    env: AppEnv, task: str, kind: str, owner: str, **grade_fields: object
) -> tuple[str, str]:
    app, clients, ids = env
    student_env = app, {**clients, "student1": clients[owner]}, ids
    sid, receipt, _ = assessments.submit(student_env, task, kind)
    url = f"/api/v1/submissions/{sid}"
    response = post(
        clients["teacher"],
        url + "/assessment",
        {
            "version_id": receipt["version_id"],
            "expected_lock_version": receipt["lock_version"],
            "outcome": "approved",
            "note": "已对照原件核定",
            **grade_fields,
        },
    )
    assert response.status_code == 200, response.text
    drain = cast(Callable[[object], int], worker.drain)
    drain(app.state.sessions)
    return url, receipt["version_id"]


def revision(client: Client, url: str, version: str) -> Form:
    return {
        "version_id": version,
        "expected_lock_version": client.get(url).json()["lock_version"],
    }


def resolve(env: AppEnv, url: str, version: str, **changes: object) -> tuple[int, int]:
    student, teacher = env[1]["student1"], env[1]["teacher"]
    appeal = url + "/assessment/appeal"
    initial = student.get(appeal)
    assert initial.status_code == 200, initial.text
    assert initial.json()["can_appeal"] is True
    reason = "请复核附件中的证明材料"
    opened = post(
        student, appeal, {**revision(student, url, version), "reason": reason}
    )
    assert opened.is_success, opened.text
    pending = teacher.get(appeal).json()
    assert pending["can_resolve"] is True
    (entry,) = pending["appeals"]
    assert entry["reason"] == reason
    note = "已查验附件，按复核结果重新核定"
    body = {
        **revision(teacher, url, version),
        "appeal_id": entry["id"],
        "note": note,
        **changes,
    }
    response = post(teacher, appeal + "/resolve", body)
    assert response.is_success, response.text
    history = student.get(appeal).json()
    (record,) = history["appeals"]
    assert record["id"] == entry["id"]
    assert record["reason"] == reason and record["response"] == note
    assert record["created_at"] == entry["created_at"]
    assert teacher.get(appeal).json()["can_resolve"] is False
    return record["original_result"]["total"], record["updated_result"]["total"]


def test_scholarship_appeal_updates_rank_and_export(app_env: AppEnv) -> None:
    _, clients, ids = app_env
    task = assessments.make_task(app_env, "scholarship")
    url, version = grade(app_env, task, "scholarship", "student1", scores=scores(4))
    grade(app_env, task, "scholarship", "student2", scores=scores(8))
    report = f"/api/v1/assessment-tasks/{task}"
    manager = clients["manager"]
    before = manager.get(report + "/results").json()["rows"]
    assert before[1]["student_id"] == ids["student1"] and before[1]["rank"] == 2
    assert resolve(app_env, url, version, scores=scores(12)) == (4, 12)
    rows = manager.get(report + "/results").json()["rows"]
    assert [(r["student_id"], r["rank"], r["total"]) for r in rows] == [
        (ids["student1"], 1, 12),
        (ids["student2"], 2, 8),
    ]
    exported = manager.get(report + "/export")
    first, second = csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig")))
    assert first["学号"] == rows[0]["number"]
    assert first["授权范围内排名"] == "1" and second["授权范围内排名"] == "2"
    assert float(first["论文"]) == float(first["总分100"]) == 12


def test_midterm_appeal_changes_conclusion(app_env: AppEnv) -> None:
    task = assessments.make_task(app_env, "midterm", required_credits=32)
    url, version = grade(
        app_env, task, "midterm", "student1", scores={}, dimensions=dimensions(10)
    )
    report = f"/api/v1/assessment-tasks/{task}/results"
    student = app_env[1]["student1"]
    assert student.get(report).json()["rows"][0]["conclusion"] == "failed"
    assert resolve(app_env, url, version, dimensions=dimensions(40)) == (50, 80)
    (row,) = student.get(report).json()["rows"]
    assert row["total"] == 80 and row["conclusion"] == "passed"


def test_concurrent_appeal_permissions_and_upheld_score(app_env: AppEnv) -> None:
    _, clients, _ = app_env
    task = assessments.make_task(app_env, "scholarship")
    url, version = grade(app_env, task, "scholarship", "student1", scores=scores(8))
    appeal = url + "/assessment/appeal"
    student, teacher = clients["student1"], clients["teacher"]
    body = {**revision(student, url, version), "reason": "请核实论文计分"}
    assert clients["student2"].get(appeal).status_code == 404
    assert post(clients["student2"], appeal, body).status_code in (403, 404)
    assert post(teacher, appeal, body).status_code == 403

    def open_appeal(key: str) -> Response:
        return post(student, appeal, body, key=key)

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(open_appeal, ("first-appeal", "second-appeal")))
    assert sum(r.is_success for r in responses) == 1
    assert any(r.status_code == 409 for r in responses)
    pending = student.get(appeal).json()
    assert pending["can_appeal"] is False and pending["can_resolve"] is False
    (entry,) = pending["appeals"]
    current = revision(teacher, url, version)
    assert post(student, appeal, {**body, **current}).status_code == 409
    decision = {**current, "appeal_id": entry["id"], "note": "经核对维持原评分"}
    endpoint = appeal + "/resolve"
    for role in ("student1", "manager"):
        assert post(clients[role], endpoint, decision).status_code == 403
    stale = {**decision, "expected_lock_version": body["expected_lock_version"]}
    assert post(teacher, endpoint, stale).status_code == 409
    result = post(teacher, endpoint, decision)
    assert result.is_success, result.text
    assert (
        post(
            teacher, endpoint, {**decision, **revision(teacher, url, version)}
        ).status_code
        == 409
    )
    (record,) = student.get(appeal).json()["appeals"]
    assert record["response"] == decision["note"]
    assert record["original_result"]["total"] == 8
    assert record["updated_result"] == record["original_result"]
