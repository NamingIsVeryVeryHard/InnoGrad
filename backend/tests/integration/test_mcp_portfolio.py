from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import test_mcp_gateway as gateway
from fastapi import FastAPI
from httpx import Client
from pydantic import TypeAdapter
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.db import Submission, Supervision
from app.intake import dispatch, jobs
from app.intake.batches import IntakeItem
from app.intake.storage import CSV, DOCX
from app.intake.students import StudentRecordSupervision
from app.seed_scenarios import docx_bytes

AppEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]
OBJECT = TypeAdapter(dict[str, object])
ROWS = TypeAdapter(list[dict[str, object]])


def _call(client: Client, name: str, **args: object) -> dict[str, object]:
    if "Authorization" not in client.headers:
        client.headers.update(gateway.token(client))
    return gateway.call(client, {}, name, **args)


def _write(client: Client, name: str, **args: object) -> dict[str, object]:
    return _call(client, name, idempotency_key=str(uuid4()), **args)


def start_import(
    app: FastAPI, client: Client, *files: tuple[str, bytes, str], auto: bool = False
) -> str:
    ticket = _write(client, "prepare_upload")
    identifiers: list[str] = []
    for file in files:
        uploaded = client.post(
            str(ticket["file_upload_url"]), files={"file": file}
        ).raise_for_status()
        identifiers.append(str(OBJECT.validate_json(uploaded.content)["file_id"]))
    args = {"file_ids": identifiers} if auto else {"purpose": "portfolio"}
    job = _write(client, "start_intake", upload_id=ticket["upload_id"], **args)
    assert job["purpose"] == "portfolio"
    assert jobs.run_one(
        app.state.sessions, app.state.test_file_root, dispatch.process, dispatch.resolve
    )
    return str(job["job_id"])


def portfolio_document(heading: str, **fields: str) -> tuple[str, bytes, str]:
    return f"{uuid4()}.docx", docx_bytes(heading, fields), DOCX


def test_teacher_coauthors_register_without_submission_and_undo(
    app_env: AppEnv,
) -> None:
    app, clients, _ = app_env
    teacher = clients["teacher"]
    paper = portfolio_document(
        "学术论文",
        题名="合著测试",
        作者="演示学生一、演示学生二",
        DOI="10.1234/innograd.coauthors",
    )
    job_id = start_import(app, teacher, paper, auto=True)
    view = _call(teacher, "preview_import", job_id=job_id, summary_only=True)
    assert view["counts"] == {"review": 1}
    (conflict,) = ROWS.validate_python(view["conflicts"])
    assert [
        c["student_number"] for c in ROWS.validate_python(conflict["candidates"])
    ] == ["student1", "student2"]
    for tool in ("classify_materials", "match_students", "extract_material_data"):
        page = _call(teacher, tool, job_id=job_id, key=conflict["key"])
        (row,) = ROWS.validate_python(page["items"])
        assert row["kind"] == "paper"
    assert _call(clients["manager"], "preview_import", job_id=job_id)["status"] == 404
    assert _call(clients["student1"], "preview_import", job_id=job_id)["status"] == 403
    assert (
        _call(teacher, "get_student_portfolio", student_number="student1")["items"]
        == []
    )
    resolved = _write(
        teacher,
        "resolve_conflicts",
        job_id=job_id,
        expected_version=view["version"],
        resolutions=[
            {"key": conflict["key"], "student_numbers": ["student2", "student1"]}
        ],
    )
    assert resolved["counts"] == {"create": 1}
    assert (
        _call(
            teacher,
            "apply_import",
            job_id=job_id,
            expected_version=view["version"],
            idempotency_key="stale",
        )["status"]
        == 409
    )

    def apply() -> dict[str, object]:
        return _call(
            teacher,
            "apply_import",
            job_id=job_id,
            expected_version=resolved["version"],
            idempotency_key="same-intent",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [future.result() for future in [pool.submit(apply) for _ in range(4)]]
    assert all(result == results[0] for result in results)
    assert results[0]["status"] == "applied"
    assert (
        _call(clients["student2"], "get_student_portfolio", student_number="student1")[
            "status"
        ]
        == 404
    )
    work_ids: set[str] = set()
    for order, number in enumerate(("student1", "student2"), 1):
        saved = _call(clients[number], "get_student_portfolio", student_number=number)
        (entry,) = ROWS.validate_python(saved["items"])
        assert entry["author_order"] == order
        assert (
            OBJECT.validate_python(entry["fields"])["doi"]
            == "10.1234/innograd.coauthors"
        )
        assert entry["evidence"]
        work_ids.add(str(entry["record_id"]))
    assert len(work_ids) == 1
    factory: sessionmaker[Session] = app.state.sessions
    with factory() as session:
        assert session.scalar(select(Submission.id)) is None
    history = _call(teacher, "get_import_history")
    assert ROWS.validate_python(history["items"])[0]["status"] == "applied"
    undo = _write(
        teacher,
        "rollback_import",
        job_id=job_id,
        expected_version=results[0]["version"],
    )
    assert undo["status"] == "rolled_back"
    assert (
        _call(teacher, "get_student_portfolio", student_number="student2")["items"]
        == []
    )
    receipts = _call(teacher, "get_receipt", job_id=job_id)
    assert [
        OBJECT.validate_python(row["data"])["action"]
        for row in ROWS.validate_python(receipts["items"])
    ] == ["rolled_back", "applied", "create", "review"]


def test_manager_new_students_mixed_sources_and_agent_evidence(app_env: AppEnv) -> None:
    app, clients, _ = app_env
    manager = clients["manager"]
    roster = ("group.csv", "学号,姓名\nA01,同名甲\nA02,同名甲\n".encode(), CSV)
    resume = portfolio_document(
        "个人简历", 姓名="同名甲", 技能="Python", 实习经历="统计实验数据"
    )
    progress = portfolio_document(
        "中期报告", 姓名="同名甲", 学号="A02", 已完成工作="完成实验"
    )
    job_id = start_import(
        app, manager, progress, roster, resume, ("copy.docx", resume[1], DOCX)
    )
    view = _call(manager, "preview_import", job_id=job_id, summary_only=True)
    assert view["counts"] == {"create": 3, "duplicate": 1, "review": 1}
    (pending,) = ROWS.validate_python(view["conflicts"])
    assert (
        _call(clients["teacher"], "get_student_portfolio", student_number="A01")[
            "status"
        ]
        == 404
    )
    correction = {"key": pending["key"], "student_numbers": ["A01"]}
    # A reloaded batch can list the duplicate before the item being corrected.
    factory: sessionmaker[Session] = app.state.sessions
    with factory.begin() as session:
        session.execute(
            update(IntakeItem)
            .where(
                IntakeItem.job_id == job_id,
                IntakeItem.data["action"].as_string() == "duplicate",
            )
            .values(created_at="2000-01-01T00:00:00+00:00")
        )
    response = _call(
        manager,
        "resolve_conflicts",
        job_id=job_id,
        expected_version=view["version"],
        idempotency_key="fake",
        resolutions=[{**correction, "fields": {"skills": "编造的技能"}}],
    )
    assert response["status"] == 422
    partial = _write(
        manager, "apply_import", job_id=job_id, expected_version=view["version"]
    )
    assert partial["status"] == "needs_input"
    assert (
        _call(
            manager,
            "cancel_job",
            job_id=job_id,
            expected_version=partial["version"],
            idempotency_key="cancel",
        )["status"]
        == 409
    )
    fixed = _write(
        manager,
        "resolve_conflicts",
        job_id=job_id,
        expected_version=partial["version"],
        resolutions=[{**correction, "fields": {"skills": "Python"}}],
    )
    result = _write(
        manager, "apply_import", job_id=job_id, expected_version=fixed["version"]
    )
    assert result["status"] == "applied"
    assert (
        _call(clients["teacher"], "get_student_portfolio", student_number="A01")[
            "status"
        ]
        == 404
    )
    saved = _call(manager, "get_student_portfolio", student_number="A01")
    (entry,) = [
        row for row in ROWS.validate_python(saved["items"]) if row["kind"] == "resume"
    ]
    assert OBJECT.validate_python(entry["fields"])["skills"] == "Python"
    assert "Python" in str(entry["evidence"])
    _write(
        manager, "rollback_import", job_id=job_id, expected_version=result["version"]
    )
    assert (
        _call(manager, "get_student_portfolio", student_number="A01")["status"] == 404
    )


def test_mixed_import_fills_only_unambiguous_blank_profile_fields(
    app_env: AppEnv,
) -> None:
    app, clients, _ = app_env
    manager = clients["manager"]
    roster = ("group.csv", "学号,姓名,专业\nA03,样本丙,计算机\n".encode(), CSV)
    resume = portfolio_document(
        "个人简历",
        姓名="样本丙",
        学号="A03",
        专业="数学",
        技能="SQL",
        研究方向="数据管理",
        年级="2026",
    )
    progress = portfolio_document(
        "中期报告",
        姓名="样本丙",
        学号="A03",
        已完成工作="整理问卷",
        培养阶段="中期",
        年级="2025",
    )
    job_id = start_import(app, manager, resume, roster, progress, auto=True)
    preview = _call(manager, "preview_import", job_id=job_id)
    pending = ROWS.validate_python(preview["items"])
    assert {
        item["kind"]: item["profile_updates"]
        for item in pending
        if item["kind"] != "roster"
    } == {
        "resume": {"direction": "数据管理"},
        "progress": {"stage": "中期"},
    }
    applied = _write(
        manager, "apply_import", job_id=job_id, expected_version=preview["version"]
    )
    saved = _call(manager, "get_student_portfolio", student_number="A03")
    profile = OBJECT.validate_python(saved["student"])
    assert profile["direction"] == "数据管理" and profile["stage"] == "中期"
    assert profile["major"] == "计算机" and profile["year"] is None
    _write(
        manager, "rollback_import", job_id=job_id, expected_version=applied["version"]
    )
    assert (
        _call(manager, "get_student_portfolio", student_number="A03")["status"] == 404
    )


def test_undo_is_local_and_replay_rechecks_supervision(app_env: AppEnv) -> None:
    app, clients, ids = app_env
    manager = clients["manager"]

    def register(number: str) -> tuple[str, object, object]:
        file = ("group.csv", f"学号,姓名\n{number},样本甲\n".encode(), CSV)
        job_id = start_import(app, manager, file)
        version = _call(manager, "preview_import", job_id=job_id)["version"]
        result = _call(
            manager,
            "apply_import",
            job_id=job_id,
            expected_version=version,
            idempotency_key=number,
        )
        assert result["status"] == "applied"
        return job_id, version, result["version"]

    first, _, applied = register("A04")
    second, version, _ = register("A05")
    _write(manager, "rollback_import", job_id=first, expected_version=applied)
    assert _call(manager, "get_job", job_id=second)["status"] == "applied"
    factory: sessionmaker[Session] = app.state.sessions
    with factory.begin() as session:
        session.execute(
            update(StudentRecordSupervision)
            .where(StudentRecordSupervision.teacher_id == ids["manager"])
            .values(valid_to="2020-01-01")
        )
    assert _call(manager, "get_job", job_id=second)["status"] == 404
    replay = _call(
        manager,
        "apply_import",
        job_id=second,
        expected_version=version,
        idempotency_key="A05",
    )
    assert replay["status"] == 404


def test_student_scope_revoked_after_preview(app_env: AppEnv) -> None:
    app, clients, ids = app_env
    teacher = clients["teacher"]
    job_id = start_import(
        app,
        teacher,
        portfolio_document("个人简历", 学号="student1", 姓名="演示学生一", 技能="Java"),
    )
    preview = _call(teacher, "preview_import", job_id=job_id)
    assert preview["counts"] == {"create": 1}
    factory: sessionmaker[Session] = app.state.sessions
    with factory.begin() as session:
        session.execute(
            update(Supervision)
            .where(
                Supervision.teacher_id == ids["teacher"],
                Supervision.student_id == ids["student1"],
            )
            .values(valid_to="2020-01-01")
        )
    assert (
        _call(
            teacher,
            "apply_import",
            job_id=job_id,
            expected_version=preview["version"],
            idempotency_key="revoked",
        )["status"]
        == 404
    )
    assert _call(teacher, "get_job", job_id=job_id)["status"] == 404
    assert (
        _call(clients["student1"], "get_student_portfolio", student_number="student1")[
            "items"
        ]
        == []
    )
