"""Exercise the registered tools and processor against isolated synthetic users."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Barrier
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from openpyxl import Workbook
from pydantic import TypeAdapter
from sqlalchemy import Engine, create_engine, event, func, select
from sqlalchemy.orm import Session

from app.db import Base, StudentProfile, Supervision, User
from app.intake.contracts import Material, Outcome
from app.intake.roster_store import StudentIntakeIssue, StudentRecordSource
from app.intake.students import (
    TOOLS,
    StudentRecord,
    StudentRecordSupervision,
    backfill_student_records,
    process,
    resolve,
    sync_legacy_student,
)
from app.materials.parsing import AttachmentText
from app.mcp.contracts import Context

_TOOL = {tool.name: tool for tool in TOOLS}
_RESULT = TypeAdapter(dict[str, object])
_ITEMS = TypeAdapter(list[dict[str, object]])


def _account(ident: str, role: str, name: str = "测试账号") -> User:
    return User(id=ident, username=ident, name=name, role=role, password_hash="unused")


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path / 'roster.db'}")

    @event.listens_for(engine, "connect")
    def _foreign_keys(connection: object, _record: object) -> None:
        import sqlite3

        assert isinstance(connection, sqlite3.Connection)
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [
                _account("manager", "manager"),
                _account("other", "manager"),
                _account("teacher", "teacher"),
                _account("unrelated", "teacher"),
                _account("operator", "operator"),
                _account("account", "student", "冯予"),
            ]
        )
        session.flush()
        session.add(
            StudentProfile(
                user_id="account",
                number="S03",
                year="2025",
                degree="硕士",
                major="计算机",
                direction="待补录",
                stage="开题",
            )
        )
        for teacher in ("teacher", "manager"):
            session.add(
                Supervision(
                    student_id="account",
                    teacher_id=teacher,
                    valid_from="2020-01-01T00:00:00+00:00",
                )
            )
        session.commit()
    yield engine
    engine.dispose()


def _ctx(session: Session, root: Path, user_id: str = "manager") -> Context:
    user = session.get(User, user_id)
    assert user is not None
    return Context(session, user, root, "https://test.invalid")


@pytest.fixture
def ctx(database: Engine, tmp_path: Path) -> Iterator[Context]:
    with Session(database, expire_on_commit=False) as session:
        yield _ctx(session, tmp_path)


def _call(ctx: Context, tool_name: str, **args: object) -> dict[str, object]:
    return _RESULT.validate_python(_TOOL[tool_name].execute(ctx, args))


def _get(ctx: Context, number: str) -> dict[str, object]:
    return _call(ctx, "get_student", student_number=number)


def _file(ctx: Context, data: bytes, name: str = "roster.csv") -> Material:
    digest = sha256(data).hexdigest()
    (ctx.root / digest).write_bytes(data)
    return Material(
        digest[:24], name, "application/octet-stream", digest, digest, len(data), []
    )


def _doc(text: str, *, ocr: bool = False) -> Material:
    data = text.encode()
    digest = sha256(data).hexdigest()
    block = AttachmentText(
        text=text,
        page_number=2,
        paragraph_id="p2-3",
        file_id=digest[:24],
        parser="ocr" if ocr else "native",
        ocr_confidence=0.4 if ocr else None,
        sha256=digest,
        reusable=True,
    )
    return Material(
        digest[:24],
        "S99-错误文件名.pdf",
        "application/pdf",
        "",
        digest,
        len(data),
        [block],
    )


def _count(ctx: Context, table: type[Base]) -> int:
    return ctx.session.scalar(select(func.count()).select_from(table)) or 0


def test_tools_identity_binding_and_revocation(ctx: Context) -> None:
    assert {tool.name for tool in TOOLS if tool.confirm and tool.write} == {
        "request_account_binding",
        "change_supervision",
    }
    assert (
        _TOOL["update_student_profile"].write and _TOOL["create_student_record"].write
    )
    unbound = _call(
        ctx, "create_student_record", student_number="0007", name="林晨", major="物理"
    )
    assert unbound["user_id"] is None
    assert _count(ctx, User) == 6
    with pytest.raises(HTTPException) as duplicate:
        _call(ctx, "create_student_record", student_number="0007", name="另一个人")
    assert duplicate.value.status_code == 409
    teacher = _ctx(ctx.session, ctx.root, "teacher")
    outside = _ctx(ctx.session, ctx.root, "unrelated")
    assert _call(teacher, "list_student_records", bound=False)["items"] == []
    with pytest.raises(HTTPException):
        _call(
            ctx,
            "change_supervision",
            student_number="0007",
            teacher_id="unrelated",
            action="add",
            expected_version=1,
        )
    changed = _call(
        ctx,
        "change_supervision",
        student_number="0007",
        teacher_id="teacher",
        action="add",
        expected_version=1,
    )
    assert _get(teacher, "0007")["student_id"] == unbound["student_id"]
    assert _call(outside, "list_student_records")["items"] == []
    ctx.session.add_all(
        [_account("0007", "student", "林晨"), _account("0008", "student", "林晨")]
    )
    ctx.session.flush()
    with pytest.raises(HTTPException):
        _call(
            ctx,
            "request_account_binding",
            student_number="0007",
            user_id="0008",
            expected_version=changed["version"],
        )
    with pytest.raises(HTTPException):
        _call(
            ctx,
            "request_account_binding",
            student_number="0007",
            user_id="0007",
            expected_version=1,
        )
    bound = _call(
        ctx,
        "request_account_binding",
        student_number="0007",
        user_id="0007",
        expected_version=changed["version"],
    )
    assert bound["student_id"] == unbound["student_id"]
    assert (
        _call(ctx, "get_student", student_id="0007")["student_id"]
        == unbound["student_id"]
    )
    assert _get(_ctx(ctx.session, ctx.root, "0007"), "0007")["major"] == "物理"
    assert _get(teacher, "0007")["user_id"] == "0007"
    assert (
        _call(
            ctx,
            "request_account_binding",
            student_number="0007",
            user_id="0007",
            expected_version=bound["version"],
        )
        == bound
    )
    with pytest.raises(HTTPException):
        _call(
            ctx,
            "request_account_binding",
            student_number="0007",
            user_id="0008",
            expected_version=bound["version"],
        )
    with pytest.raises(HTTPException):
        _call(
            ctx,
            "change_supervision",
            student_number="0007",
            teacher_id="other",
            action="remove",
            expected_version=bound["version"],
        )
    _call(
        ctx,
        "change_supervision",
        student_number="0007",
        teacher_id="teacher",
        action="remove",
        expected_version=bound["version"],
    )
    with pytest.raises(HTTPException) as revoked:
        _get(teacher, "0007")
    assert revoked.value.status_code == 404
    assert _get(ctx, "0007")["student_id"] == unbound["student_id"]


def test_legacy_backfill_preserves_ids_and_reports_missing_profiles(
    ctx: Context,
) -> None:
    ctx.session.add(_account("missing", "student"))
    ctx.session.flush()
    profile = _get(ctx, "S03")
    assert profile["student_id"] == "account" and profile["version"] == 0
    report = backfill_student_records(ctx.session)
    assert report["mapped"] == 1
    assert report["anomalies"] == [
        {"user_id": "missing", "reason": "missing_student_profile"}
    ]
    assert backfill_student_records(ctx.session) == report
    assert _count(ctx, StudentRecord) == 1
    student_ctx = _ctx(ctx.session, ctx.root, "account")
    assert _get(student_ctx, "S03")["student_id"] == "account"
    missing = _ctx(ctx.session, ctx.root, "missing")
    assert _call(missing, "get_student", student_id="missing")["user_id"] == "missing"
    _call(
        ctx,
        "update_student_profile",
        student_id="account",
        direction="智能教育",
        expected_version=1,
    )
    old = ctx.session.get(StudentProfile, "account")
    assert old is not None and old.direction == "智能教育"
    old.direction = "计算机视觉"
    projected = sync_legacy_student(ctx.session, "account")
    assert projected.direction == "计算机视觉"
    assert _get(student_ctx, "S03")["direction"] == "计算机视觉"
    teacher = _ctx(ctx.session, ctx.root, "teacher")
    link = ctx.session.scalar(
        select(Supervision).where(Supervision.teacher_id == "teacher")
    )
    assert link is not None
    link.valid_to = "2021-01-01"
    assert _call(teacher, "list_student_records")["items"] == []
    with pytest.raises(HTTPException):
        _call(teacher, "get_student", student_id="account")


@pytest.mark.parametrize("reverse", [True, False])
def test_whole_batch_then_resolve_and_replay(ctx: Context, reverse: bool) -> None:
    rows = [
        "S01,林晨,人工智能",
        "S02,林晨,教育学",
        "S03,冯予,计算机",
        "S04,赵明,物理",
        "S04,张扬,化学",
    ]
    if reverse:
        rows.reverse()
    roster = _file(ctx, ("学籍号,学生,专业\n" + "\n".join(rows)).encode("utf-8-sig"))
    proof = _doc("兹证明林晨同学已完成实践。")
    form = _doc("姓名：冯予 学号：S03 研究方向：计算机视觉")
    batch = [proof, form, roster, replace(roster, file_id="duplicate")]
    if reverse:
        batch.reverse()
    preview = process(ctx, batch, True)
    assert len(preview) == 5
    assert (
        _count(ctx, StudentRecord)
        == _count(ctx, StudentRecordSource)
        == _count(ctx, StudentIntakeIssue)
        == 0
    )
    outcomes = {item.key: item for item in process(ctx, batch, False)}
    conflict = outcomes["student:S04"]
    assert (
        conflict.status == "needs_input"
        and conflict.data["reason"] == "conflicting_sources"
    )
    assert len(_ITEMS.validate_python(conflict.data["evidence"])) == 6
    assert outcomes["student:S03"].data["action"] == "filled"
    assert (
        outcomes["student:S01"].data["action"]
        == outcomes["student:S02"].data["action"]
        == "created"
    )
    assert _get(ctx, "S03")["direction"] == "计算机视觉"
    assert _count(ctx, StudentRecord) == 3
    assert _count(ctx, StudentRecordSource) == 4
    assert _count(ctx, StudentIntakeIssue) == 2
    assert _count(ctx, User) == 6
    issue = outcomes[f"student-file:{proof.sha256}"]
    candidates = _ITEMS.validate_python(issue.data["candidates"])
    assert [item["student_number"] for item in candidates] == ["S01", "S02"]
    with pytest.raises(HTTPException):
        resolve(ctx, issue, {"student_number": "S03"})
    with pytest.raises(HTTPException):
        resolve(ctx, conflict, {"student_number": "S01"})
    with pytest.raises(HTTPException):
        resolve(ctx, issue, {"student_number": "S01", "other": "field"})
    ctx.session.commit()
    resolved = resolve(ctx, issue, {"student_number": "S02"})
    assert (
        resolved.status == "done"
        and resolved.data["student_id"] == _get(ctx, "S02")["student_id"]
    )
    assert resolve(ctx, issue, {"student_number": "S02"}).status == "skipped"
    with pytest.raises(HTTPException):
        resolve(ctx, issue, {"student_number": "S01"})
    assert _count(ctx, StudentRecordSource) == 5
    again = process(ctx, list(reversed(batch)), False)
    assert all(item.status == "skipped" for item in again)
    assert _count(ctx, StudentRecordSource) == 5
    assert _count(ctx, StudentIntakeIssue) == 2
    evidence = _ITEMS.validate_python(
        _get(_ctx(ctx.session, ctx.root, "account"), "S03")["evidence"]
    )
    assert any(
        item["field"] == "direction"
        and item["page_number"] == 2
        and item["paragraph_id"] == "p2-3"
        and item["quote"] == "研究方向：计算机视觉"
        and item["original"] == "待补录"
        for item in evidence
    )
    assert not any(item["value"] == "林晨" for item in evidence)


def test_spreadsheet_formatting_and_cell_references(ctx: Context) -> None:
    book = Workbook()
    sheet = book.create_sheet("2026级")
    sheet.append(["新生名单"])
    sheet.merge_cells("A1:E1")
    sheet.append(["培养单位", "学生", "学籍号", "指导教师", "研究方向"])
    sheet.append(["信息学院", "张明", 7, "老师", "计算机视觉"])
    sheet.cell(3, 3).number_format = "00000"
    sheet.append(["信息学院", "王宁", "0012", "老师", "=1+2"])
    buffer = BytesIO()
    book.save(buffer)
    book.close()
    result = {
        item.key: item
        for item in process(ctx, [_file(ctx, buffer.getvalue(), "a.xlsx")], False)
    }
    assert result["student:00007"].status == "done"
    assert result["student:0012"].status == "needs_input"
    record = _get(ctx, "00007")
    assert record["direction"] == "计算机视觉"
    assert _count(ctx, StudentRecordSupervision) == 1
    evidence = _ITEMS.validate_python(record["evidence"])
    assert any(
        item["cell"] == "C3"
        and item["sheet"] == "2026级"
        and item["header"] == "学籍号"
        and item["value"] == "00007"
        for item in evidence
    )
    assert all(item["field"] not in ("teacher", "unit") for item in evidence)


def test_scope_rechecked_on_read_write_and_resolution(ctx: Context) -> None:
    row = _file(ctx, "学号,姓名,年级\nS03,冯予,2026".encode())
    document = _doc("姓名：冯予")
    issue = process(ctx, [document], False)[0]
    for ident in ("teacher", "account", "operator"):
        unauthorized = _ctx(ctx.session, ctx.root, ident)
        with pytest.raises(HTTPException):
            process(unauthorized, [row], False)
        with pytest.raises(HTTPException):
            _call(
                unauthorized,
                "create_student_record",
                student_number="S09",
                name="王小明",
            )
    other = _ctx(ctx.session, ctx.root, "other")
    with pytest.raises(HTTPException):
        resolve(other, issue, {"student_number": "S03"})
    link = ctx.session.scalar(
        select(Supervision).where(Supervision.teacher_id == "manager")
    )
    assert link is not None
    link.valid_to = "2021-01-01"
    with pytest.raises(HTTPException):
        resolve(ctx, issue, {"student_number": "S03"})
    denied = process(ctx, [row], False)[0]
    assert denied.status == "needs_input" and "student_id" not in denied.data
    assert _count(ctx, StudentRecord) == _count(ctx, StudentRecordSource) == 0
    ctx.user.enabled = 0
    with pytest.raises(HTTPException):
        process(ctx, [row], False)


def test_manual_clear_and_nonempty_conflicts_freeze_changes(ctx: Context) -> None:
    _call(ctx, "update_student_profile", student_number="S03", direction=None)
    result = process(
        ctx, [_file(ctx, "学号,姓名,年级,方向\nS03,冯予,2026,教育".encode())], False
    )[0]
    assert result.data["reason"] == "profile_conflict"
    assert result.data["conflicts"] == ["year", "direction"]
    record = _get(ctx, "S03")
    assert record["direction"] is None and record["year"] == "2025"
    assert _count(ctx, StudentRecordSource) == 0


def test_no_automatic_creation_from_documents_or_ocr(ctx: Context) -> None:
    form = _doc("学号：S06 姓名：严明 专业：教育学")
    weak = _doc("学号：S03 姓名：冯予 方向：不确定", ocr=True)
    multiple = _doc("学号：S03 姓名：冯予\n学号：S07 姓名：李四")
    pending = process(ctx, [form, weak, multiple], False)
    assert len(pending) == 3 and all(
        outcome.status == "needs_input" for outcome in pending
    )
    assert _count(ctx, StudentRecordSource) == _count(ctx, StudentRecord) == 0
    roster = _file(ctx, "学号,姓名\nS06,严明".encode())
    result = process(ctx, [roster], False)[0]
    assert result.data["sources_added"] == 2
    earlier = next(item for item in pending if item.data["reason"] == "await_roster")
    assert result.data["resolved_case_ids"] == [earlier.data["case_id"]]
    assert _get(ctx, "S06")["major"] == "教育学"
    assert _get(ctx, "S03")["direction"] == "待补录"
    assert process(ctx, [form], False)[0].status == "skipped"


def test_errors_isolated_and_bounded(ctx: Context) -> None:
    normal = _file(ctx, "编号,学生姓名,学号\n1,李明,003".encode("gb18030"))
    malformed = _file(ctx, b"not-zip", "bad.xlsx")
    ambiguous = _file(ctx, "学号,姓名,学生\n1,甲,乙".encode())
    oversized = _file(ctx, ("学号,姓名\n" + "1,甲\n" * 2501).encode())
    archive = BytesIO()
    with ZipFile(archive, "w") as z:
        z.writestr("xl/other.xml", b"<!DOCTYPE root>")
    forbidden = _file(ctx, archive.getvalue(), "unsafe.xlsx")
    traversal = replace(normal, storage_key="../roster.csv", sha256="a" * 64)
    damaged = replace(normal, sha256="b" * 64)
    outcomes = process(
        ctx,
        [normal, malformed, ambiguous, oversized, forbidden, traversal, damaged],
        False,
    )
    assert sorted(item.status for item in outcomes) == [
        "done",
        *["failed"] * 5,
        "needs_input",
    ]
    assert _get(ctx, "003")["name"] == "李明"
    with pytest.raises(HTTPException) as too_many:
        process(ctx, [normal] * 65, False)
    assert too_many.value.status_code == 413


def test_intake_rolls_back_with_outer_transaction(
    ctx: Context, database: Engine
) -> None:
    row = _file(ctx, "学号,姓名\nS01,林晨".encode())
    process(ctx, [row], False)
    ctx.session.rollback()
    with Session(database) as fresh:
        assert fresh.scalar(select(StudentRecord)) is None
        assert fresh.scalar(select(StudentRecordSource)) is None


def test_concurrent_retransmit_creates_one_record(
    ctx: Context, database: Engine
) -> None:
    roster = _file(ctx, "学生姓名,学号\n林晨,S01".encode())
    barrier = Barrier(2)

    def run() -> Outcome:
        with Session(database) as session:
            local = _ctx(session, ctx.root)
            barrier.wait(timeout=5)
            result = process(local, [roster], False)[0]
            session.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(run), pool.submit(run)
        results = [first.result(timeout=15), second.result(timeout=15)]
    assert {result.status for result in results} == {"done", "skipped"}
    assert _count(ctx, StudentRecord) == _count(ctx, StudentRecordSource) == 1


def test_missing_profile_requires_explicit_repair(ctx: Context) -> None:
    ctx.session.add(_account("0009", "student", "刘明"))
    ctx.session.flush()
    ctx.session.add(
        Supervision(student_id="0009", teacher_id="manager", valid_from="2020-01-01")
    )
    row = _file(ctx, "学号,姓名,方向\n0009,刘明,视觉".encode())
    assert process(ctx, [row], False)[0].data["reason"] == "missing_profile"
    assert _count(ctx, StudentRecord) == 0
    _call(ctx, "update_student_profile", student_id="0009", major="计算机")
    profile = ctx.session.get(StudentProfile, "0009")
    assert profile and profile.number == "0009" and profile.major == "计算机"
    assert process(ctx, [row], False)[0].data["action"] == "filled"
    assert profile.direction == "视觉"


def test_binding_carries_expiry_and_list_pages(ctx: Context) -> None:
    ctx.session.add(_account("0002", "student", "李思"))
    ctx.session.flush()
    record = _call(ctx, "create_student_record", student_number="0002", name="李思")
    assert (
        _call(ctx, "create_student_record", student_number="0002", name="李思")[
            "action"
        ]
        == "existing"
    )
    grant = _call(
        ctx,
        "change_supervision",
        student_number="0002",
        action="add",
        teacher_id="teacher",
        expected_version=record["version"],
    )
    teacher_link = ctx.session.scalar(
        select(StudentRecordSupervision).where(
            StudentRecordSupervision.teacher_id == "teacher"
        )
    )
    assert teacher_link is not None
    teacher_link.valid_to = "2090-05-01T00:00:00+00:00"
    _call(
        ctx,
        "request_account_binding",
        student_id=record["student_id"],
        user_id="0002",
        expected_version=grant["version"],
    )
    transferred = ctx.session.scalar(
        select(Supervision).where(
            Supervision.student_id == "0002", Supervision.teacher_id == "teacher"
        )
    )
    assert transferred is not None and transferred.valid_to == teacher_link.valid_to
    _call(ctx, "create_student_record", student_number="0003", name="李思")
    first = _call(ctx, "list_student_records", name="李思", limit=1)
    second = _call(
        ctx, "list_student_records", name="李思", limit=1, after=first["next_after"]
    )
    assert first["next_after"] and second["next_after"] is None
    pages = _ITEMS.validate_python(first["items"]) + _ITEMS.validate_python(
        second["items"]
    )
    assert {item["student_number"] for item in pages} == {"0002", "0003"}
    unbound = _ITEMS.validate_python(
        _call(ctx, "list_student_records", bound=False)["items"]
    )
    assert [item["student_number"] for item in unbound] == ["0003"]


def test_correction_requires_a_new_trusted_roster(ctx: Context) -> None:
    conflict = _file(ctx, "学号,姓名\nS04,赵明\nS04,王明".encode())
    issue = process(ctx, [conflict], False)[0]
    _call(ctx, "create_student_record", student_number="S04", name="王明")
    with pytest.raises(HTTPException):
        resolve(ctx, issue, {"student_number": "S04"})
    corrected = _file(ctx, "学号,姓名,年级\nS04,王明,2026".encode())
    process(ctx, [corrected], False)
    result = resolve(ctx, issue, {"student_number": "S04"})
    assert result.data["corrected_file_id"] == corrected.file_id
    assert _count(ctx, StudentRecordSource) == 1
    assert ctx.session.scalar(select(StudentRecordSource.file_id)) == corrected.file_id


def test_mixed_rosters_never_choose_a_conflicting_identity(ctx: Context) -> None:
    first = _file(ctx, "学号,姓名\nA1,陆一\nA2,陆一".encode())
    second = _file(
        ctx, "学生学号,学生姓名,研究方向\nA1,张一,计算机\nA2,陆一,工程".encode()
    )
    proof = _doc("陆一")
    batch = process(ctx, [first, proof, second], False)
    assert len(batch) == 3
    assert _count(ctx, StudentRecord) == 1
    assert _get(ctx, "A2")["direction"] == "工程"
    question = next(item for item in batch if item.data.get("reason") == "identify")
    assert question.status == "needs_input"
    candidates = _ITEMS.validate_python(question.data["candidates"])
    assert [item["student_number"] for item in candidates] == ["A2"]


def test_revoked_between_person_writes(ctx: Context) -> None:
    # Simulate the supervisory link ending immediately after the first row is saved.
    ctx.session.connection().exec_driver_sql(
        """CREATE TRIGGER revoke_second AFTER INSERT ON student_record_sources
        BEGIN
        UPDATE supervisions SET valid_to = '2021-01-01'
        WHERE teacher_id = 'manager' AND student_id = 'account';
        END"""
    )
    roster = _file(ctx, "学号,姓名,研究方向\nS01,林晨,视觉\nS03,冯予,视觉".encode())
    first, second = process(ctx, [roster], False)
    assert first.status == "done"
    assert second.status == "needs_input" and second.data["reason"] == "scope"
    assert _count(ctx, StudentRecord) == _count(ctx, StudentRecordSource) == 1
    previous = ctx.session.get(StudentProfile, "account")
    assert previous is not None and previous.direction == "待补录"
