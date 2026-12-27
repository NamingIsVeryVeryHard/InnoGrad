import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import TypeAdapter
from sqlalchemy import Engine, create_engine, func, select, text, update
from sqlalchemy.orm import Session

from app.db import Base, StudentProfile, Supervision, User, connect
from app.intake.batches import IntakeJob, IntakeUpload
from app.intake.portfolio_db import (
    PortfolioContribution,
    PortfolioProfileEffect,
    PortfolioWork,
)
from app.intake.portfolio_store import apply, portfolio, preview, rollback
from app.intake.portfolio_types import Citation, Kind, Owner, Proposal
from app.intake.students import (
    StudentLocator,
    StudentRecord,
    UpdateStudent,
    find_student,
    update_student_profile,
)
from app.mcp.contracts import Context

_ITEMS = TypeAdapter(list[dict[str, object]])
_FIELDS = TypeAdapter(dict[str, str])
_ALICE = Owner(student_number="S01", name="甲同学", author_order=1)
_BOB = Owner(student_number="S02", name="乙同学", author_order=2)
_NEW = Owner(student_number="0009", name="新同学")


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Engine]:
    admin: Engine | None = None
    name = f"portfolio_{uuid4().hex}"
    if request.param == "postgresql":
        server = os.getenv("PORTFOLIO_TEST_POSTGRES")
        if not server:
            pytest.skip("PORTFOLIO_TEST_POSTGRES is not set")
        admin = create_engine(f"{server}/postgres", isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            _ = connection.execute(text(f"CREATE DATABASE {name}"))
        database, _ = connect(f"{server}/{name}")
    else:
        database, _ = connect(f"sqlite:///{tmp_path / 'portfolio.db'}")
    Base.metadata.create_all(database)
    with Session(database) as session:
        for ident, role, label in (
            ("manager", "manager", "管理"),
            ("teacher", "teacher", "导师"),
            ("outsider", "teacher", "外部"),
            ("alice", "student", "甲同学"),
            ("bob", "student", "乙同学"),
        ):
            session.add(
                User(
                    id=ident,
                    username=ident,
                    name=label,
                    role=role,
                    password_hash="unused",
                )
            )
        session.flush()
        for ident, number in (("alice", "S01"), ("bob", "S02")):
            session.add(
                StudentProfile(
                    user_id=ident,
                    number=number,
                    year="2025",
                    degree="硕士",
                    major="计算机",
                    direction="待补录",
                    stage="开题",
                )
            )
            for teacher in ("manager", "teacher"):
                session.add(
                    Supervision(
                        student_id=ident,
                        teacher_id=teacher,
                        valid_from="2020-01-01T00:00:00+00:00",
                    )
                )
        session.commit()
    yield database
    database.dispose()
    if admin is not None:
        with admin.connect() as connection:
            _ = connection.execute(text(f"DROP DATABASE {name}"))
        admin.dispose()


def _context(session: Session, user_id: str) -> Context:
    user = session.get(User, user_id)
    assert user is not None
    return Context(session, user, Path("."), "https://test.invalid")


@pytest.fixture
def ctx(engine: Engine) -> Iterator[Context]:
    with Session(engine, expire_on_commit=False) as session:
        yield _context(session, "manager")


def _item(kind: Kind, *owners: Owner, key: str = "", **fields: str) -> Proposal:
    source = key or uuid4().hex
    title = fields.get("title", "材料")
    return Proposal(
        key=source,
        file_id=source[:24],
        sha256=sha256(source.encode()).hexdigest(),
        kind=kind,
        title=title,
        fields=fields,
        evidence=[Citation(field=name, quote=value) for name, value in fields.items()],
        students=list(owners),
        action="create",
    )


def _job(ctx: Context) -> str:
    ident = str(uuid4())
    ctx.session.add(
        IntakeUpload(
            id=ident, owner_id=ctx.user.id, owner_role=ctx.user.role, scope_ids=[]
        )
    )
    ctx.session.flush()
    ctx.session.add(
        IntakeJob(
            id=ident,
            upload_id=ident,
            owner_id=ctx.user.id,
            owner_role=ctx.user.role,
            scope_ids=[],
            purpose="auto",
            selection_digest="",
            file_ids=[],
        )
    )
    ctx.session.commit()
    return ident


def _import(ctx: Context, *items: Proposal) -> tuple[str, list[Proposal]]:
    job = _job(ctx)
    checked = preview(ctx, list(items))
    apply(ctx, job, checked)
    ctx.session.commit()
    return job, checked


def _undo(ctx: Context, job: str) -> dict[str, int]:
    counts = rollback(ctx, job)
    ctx.session.commit()
    return counts


def _read(ctx: Context, number: str) -> list[dict[str, object]]:
    student = find_student(ctx, StudentLocator(student_number=number))
    assert student is not None
    return _ITEMS.validate_python(portfolio(ctx, student, 0, 50)["items"])


def _value(ctx: Context, number: str, field: str) -> object:
    student = find_student(ctx, StudentLocator(student_number=number))
    assert student is not None
    return student.view()[field]


def _actions(items: list[Proposal]) -> list[str]:
    return [item.action for item in items]


def _paper(*owners: Owner, **fields: str) -> Proposal:
    return _item(
        "paper",
        *owners,
        **{"title": "图学习方法", "authors": "甲同学、乙同学"} | fields,
    )


def test_batch_merges_a_paper_its_acceptance_and_coauthors(ctx: Context) -> None:
    job, checked = _import(
        ctx,
        _paper(
            _ALICE,
            _BOB,
            doi="10.1000/ABC",
            publication_status="published",
            student_number="S01",
        ),
        _item(
            "acceptance",
            _ALICE,
            title="图学习方法",
            publication_status="accepted",
            acceptance_date="2026-01-02",
        ),
    )
    assert _actions(checked) == ["create", "update"]
    alice, bob = _read(ctx, "S01"), _read(ctx, "S02")
    assert [row["record_id"] for row in alice] == [row["record_id"] for row in bob]
    assert (alice[0]["author_order"], bob[0]["author_order"]) == (1, 2)
    fields = _FIELDS.validate_python(alice[0]["fields"])
    assert fields["publication_status"] == "published"
    assert fields["acceptance_date"] == "2026-01-02"
    assert "acceptance_date" not in _FIELDS.validate_python(bob[0]["fields"])
    assert "S01" not in str(bob)
    assert _undo(ctx, job) == {
        "contributions": 3,
        "students": 0,
        "fields": 0,
        "preserved": 0,
    }
    assert _read(ctx, "S01") == _read(ctx, "S02") == []
    assert ctx.session.scalar(select(func.count(PortfolioContribution.id))) == 3
    assert _undo(ctx, job)["contributions"] == 0


def test_repeat_upload_is_duplicate_and_rollback_keeps_later_sources(
    ctx: Context,
) -> None:
    first, _ = _import(ctx, _paper(_ALICE, doi="10.1000/abc"))
    assert _actions(
        preview(ctx, [_paper(_ALICE, doi="https://doi.org/10.1000/ABC")])
    ) == ["duplicate"]
    second, checked = _import(ctx, _paper(_ALICE, _BOB, journal="学报"))
    assert _actions(checked) == ["update"]
    assert ctx.session.scalar(select(func.count(PortfolioWork.id))) == 1
    _ = _undo(ctx, first)
    fields = _FIELDS.validate_python(_read(ctx, "S01")[0]["fields"])
    assert fields == {
        "title": "图学习方法",
        "authors": "甲同学、乙同学",
        "journal": "学报",
    }
    assert _actions(preview(ctx, [_paper(_ALICE, doi="10.1000/other")])) == ["update"]
    _ = _undo(ctx, second)
    assert _read(ctx, "S02") == []


def test_conflicts_wait_for_a_partial_correction(ctx: Context) -> None:
    _ = _import(
        ctx,
        _item(
            "transcript", _ALICE, title="算法", course="算法", term="2025秋", grade="A"
        ),
    )
    clash = _item(
        "transcript",
        _ALICE,
        title="算法",
        course="算法",
        term="2025秋",
        grade="A+",
        credits="3",
    )
    ready = _item("award", _BOB, title="竞赛", date="2026-05-01")
    job, checked = _import(ctx, clash, ready)
    assert _actions(checked) == ["review", "create"]
    assert "A+" in checked[0].reason
    assert len(_read(ctx, "S02")) == 1
    fixed = {key: value for key, value in clash.fields.items() if key != "grade"}
    again = preview(
        ctx,
        [
            checked[0].model_copy(update={"fields": fixed}),
            checked[1].model_copy(update={"action": "applied"}),
        ],
    )
    assert _actions(again) == ["update", "applied"]
    apply(ctx, job, again)
    ctx.session.commit()
    fields = _FIELDS.validate_python(_read(ctx, "S01")[0]["fields"])
    assert (fields["grade"], fields["credits"]) == ("A", "3")


def test_batch_contradiction_blocks_every_side(ctx: Context) -> None:
    checked = preview(
        ctx, [_paper(_ALICE, doi="10.1000/a"), _paper(_BOB, doi="10.1000/b")]
    )
    assert _actions(checked) == ["review", "review"]
    fixed = checked[1].model_copy(
        update={"fields": {**checked[1].fields, "doi": "10.1000/a"}}
    )
    assert _actions(preview(ctx, [checked[0], fixed])) == ["create", "update"]


def test_grouping_does_not_depend_on_file_order(ctx: Context) -> None:
    letter = _item("acceptance", _ALICE, title="图学习方法")
    other = _item("paper", _BOB, title="图学习方法", doi="10.1000/a")
    bridge = _item("paper", _ALICE, title="图学习方法", doi="10.1000/a")
    _, checked = _import(ctx, letter, other, bridge)
    assert _actions(checked) == ["create", "update", "update"]
    assert ctx.session.scalar(select(func.count(PortfolioWork.id))) == 1


def test_new_student_in_batch_is_removed_with_its_import(ctx: Context) -> None:
    job, checked = _import(
        ctx,
        _item("award", _NEW, title="竞赛"),
        _item("roster", _NEW, major="物理"),
        _item("roster", _NEW, major="物理", year="2026"),
    )
    assert _actions(checked) == ["create", "create", "update"]
    assert _value(ctx, "0009", "year") == "2026"
    assert len(_read(ctx, "0009")) == 1
    assert _undo(ctx, job) == {
        "contributions": 1,
        "students": 1,
        "fields": 0,
        "preserved": 0,
    }
    assert find_student(ctx, StudentLocator(student_number="0009")) is None
    assert ctx.session.scalar(select(PortfolioProfileEffect.after)) is not None
    assert _actions(preview(ctx, [_item("roster", _NEW, major="物理")])) == ["create"]
    assert _actions(preview(ctx, [_item("award", _NEW, title="竞赛")])) == ["review"]


@pytest.mark.parametrize("later", ["edit", "contribution", "fill"])
def test_new_student_with_later_work_survives(ctx: Context, later: str) -> None:
    job, _ = _import(ctx, _item("roster", _NEW, major="物理"))
    following = ""
    if later == "edit":
        _ = update_student_profile(
            ctx, UpdateStudent(student_number="0009", stage="开题")
        )
        ctx.session.commit()
    elif later == "contribution":
        following, _ = _import(ctx, _item("award", _NEW, title="竞赛"))
    else:
        following, _ = _import(ctx, _item("roster", _NEW, year="2026"))
        assert _undo(ctx, following)["fields"] == 1
        assert _undo(ctx, job)["students"] == 1
        return
    assert _undo(ctx, job)["preserved"] == 1
    assert _value(ctx, "0009", "major") == "物理"
    if following:
        assert len(_read(ctx, "0009")) == 1


def test_profile_fill_restores_blanks_but_not_manual_edits(ctx: Context) -> None:
    ctx.session.get_one(StudentProfile, "alice").stage = ""
    ctx.session.commit()
    row = _item("roster", _ALICE, direction="图学习", stage="中期", major="计算机")
    job, checked = _import(ctx, row)
    assert _actions(checked) == ["update"]
    _ = update_student_profile(ctx, UpdateStudent(student_number="S01", stage="答辩"))
    ctx.session.commit()
    counts = _undo(ctx, job)
    assert (counts["fields"], counts["preserved"]) == (1, 1)
    assert _value(ctx, "S01", "stage") == "答辩"
    assert ctx.session.get_one(StudentProfile, "alice").direction == "待补录"
    assert _actions(
        preview(
            ctx,
            [
                _item("roster", _ALICE, direction="图学习"),
                _item("roster", _BOB, major="物理"),
            ],
        )
    ) == ["update", "review"]


def test_permissions_are_checked_when_writing(ctx: Context) -> None:
    teacher = _context(ctx.session, "teacher")
    outsider = _context(ctx.session, "outsider")
    assert _actions(preview(outsider, [_paper(_ALICE)])) == ["review"]
    assert _actions(preview(teacher, [_item("roster", _NEW, major="物理")])) == [
        "review"
    ]
    job, _ = _import(teacher, _paper(_ALICE))
    checked = preview(teacher, [_item("award", _ALICE, title="竞赛")])
    with pytest.raises(HTTPException) as foreign:
        _ = rollback(ctx, job)
    assert foreign.value.status_code == 403
    _ = ctx.session.execute(
        update(Supervision)
        .where(Supervision.teacher_id == "teacher")
        .values(valid_to="2021-01-01T00:00:00+00:00")
    )
    ctx.session.commit()
    with pytest.raises(HTTPException) as revoked:
        apply(teacher, _job(teacher), checked)
    assert revoked.value.status_code == 409
    ctx.session.rollback()
    assert _undo(teacher, job)["preserved"] == 1
    assert len(_read(ctx, "S01")) == 1


def test_stale_preview_writes_nothing(ctx: Context) -> None:
    checked = preview(
        ctx,
        [_item("award", _BOB, title="竞赛"), _item("roster", _ALICE, direction="图")],
    )
    _ = update_student_profile(ctx, UpdateStudent(student_number="S01", direction="甲"))
    ctx.session.commit()
    job = _job(ctx)
    with pytest.raises(HTTPException) as stale:
        apply(ctx, job, checked)
    assert stale.value.status_code == 409
    ctx.session.rollback()
    assert _read(ctx, "S02") == []


def test_concurrent_imports_share_one_identity(engine: Engine, ctx: Context) -> None:
    jobs = [(_job(ctx), _ALICE), (_job(ctx), _BOB)]
    ctx.session.close()
    barrier = Barrier(2)

    def write(job: str, owner: Owner) -> int:
        with Session(engine, expire_on_commit=False) as session:
            local = _context(session, "manager")
            checked = preview(local, [_paper(owner, doi="10.1000/abc")])
            session.commit()
            _ = barrier.wait()
            if engine.dialect.name == "sqlite":
                _ = session.execute(text("BEGIN IMMEDIATE"))
            try:
                apply(local, job, checked)
                session.commit()
            except HTTPException as error:
                session.rollback()
                return error.status_code
            return 200

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(write, *zip(*jobs, strict=True)))
    assert sorted(results) == [200, 409]
    with Session(engine) as session:
        assert session.scalar(select(func.count(PortfolioWork.id))) == 1
        assert session.scalar(select(func.count(PortfolioContribution.id))) == 1
        assert session.scalar(select(func.count(StudentRecord.id))) == 1
