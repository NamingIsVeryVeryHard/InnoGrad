"""Build the isolated, synthetic data set used to review the growth pages."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict, cast

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from . import access, db, seed
from .growth import portraits
from .seed_rich import assessment_review
from .seed_scenarios import docx_bytes

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "portrait-review"
REVIEW = Path(__file__).resolve().parents[1] / "runtime" / "portrait-review"
Form = dict[str, object]


class Material(TypedDict):
    id: str
    student_id: str
    kind: str
    task_id: str | None
    status: str
    created_at: str
    submitted_at: str
    version_id: str
    reviewed_at: str | None
    archived_at: str | None
    period: str | None
    form: Form
    file_ids: list[str]
    file_roles: dict[str, str]
    references: list[str]
    requirements: Form | None
    simulated_exception: bool


def read_rows(name: str) -> list[Form]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def add_material(
    session: Session,
    files: Path,
    m: Material,
    versions: dict[str, Material],
    rules: Form,
    teacher: str,
    actor: str,
) -> None:
    form, kind, owner = m["form"], m["kind"], m["student_id"]
    title = str(form["title"])
    if not title.startswith("[模拟]"):
        raise ValueError("材料缺少模拟标记")
    refs = [versions[key] for key in m["references"]]
    if any(ref["student_id"] != owner or not ref["archived_at"] for ref in refs):
        raise ValueError("引用必须来自同一学生的归档")
    draft = {"form": form, "file_ids": m["file_ids"], "file_roles": m["file_roles"]}
    sub = db.Submission(
        id=m["id"],
        student_id=owner,
        kind=kind,
        task_id=m["task_id"],
        reviewer_id=teacher,
        status=m["status"],
        created_at=m["created_at"],
        lock_version=3 if m["archived_at"] else 2,
        draft={**draft, "reference_ids": [r["id"] for r in refs]},
    )
    session.add(sub)
    session.flush()
    attachments: list[Form] = []
    for fid in m["file_ids"]:
        data = docx_bytes(title, form)
        storage = db.uid()
        (files / storage).write_bytes(data)
        file = db.File(
            id=fid,
            owner_id=owner,
            submission_id=sub.id,
            name=title + ".docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            storage_key=storage,
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
        )
        session.add(file)
        attachments.append(
            {
                "id": fid,
                "name": file.name,
                "storage_key": storage,
                "sha256": file.sha256,
                "media_type": file.media_type,
            }
        )
    snapshot: Form = {
        **draft,
        "simulation": True,
        "review_workflow": "simulation",
        "period": m["period"],
        "requirements": rules,
        "late": False,
        "correction_id": None,
        "references": [
            {
                "submission_id": r["id"],
                "kind": r["kind"],
                "version_id": r["version_id"],
                "recognition": "archived",
                "form": r["form"],
            }
            for r in refs
        ],
    }
    version = db.Version(
        id=m["version_id"],
        submission_id=sub.id,
        number=1,
        snapshot=snapshot,
        created_at=m["submitted_at"],
    )
    session.add(version)
    session.flush()
    sub.current_version_id = version.id
    if m["simulated_exception"]:
        pack = {"version_id": version.id, "snapshot": snapshot, "files": attachments}
        session.add(
            db.AIJob(
                submission_id=sub.id,
                version_id=version.id,
                requested_by=owner,
                input_pack=pack,
                input_hash=hashlib.sha256(
                    json.dumps(pack, sort_keys=True).encode()
                ).hexdigest(),
                status="succeeded",
                attempts=1,
                created_at=m["submitted_at"],
                finished_at=m["submitted_at"],
                config={"mode": "agent", "simulation": True, "workflow": "simulation"},
                result={
                    "mode": "agent",
                    "simulation": True,
                    "automatic_approval": False,
                    "checks": [],
                    "routing": {
                        "state": "exception",
                        "reason": "[模拟] 附件需要人工核验",
                    },
                },
            )
        )
    if m["reviewed_at"]:
        returned = m["status"] == "returned"
        decision = db.Decision(
            version_id=version.id,
            reviewer_id=actor,
            actor_type="simulation",
            outcome="returned" if returned else "approved",
            created_at=m["reviewed_at"],
            opinion="[模拟] 请补充材料依据。" if returned else "[模拟] 仅供审阅演示。",
        )
        session.add(decision)
        session.flush()
        if kind in ("midterm", "scholarship"):
            session.add(assessment_review(kind, decision, form, rules))
        if m["archived_at"]:
            archive = db.Archive(
                version_id=version.id,
                decision_id=decision.id,
                created_at=m["archived_at"],
            )
            session.add(archive)
            session.flush()
            sub.effective_archive_id = archive.id
            make_snapshot = cast(
                Callable[[Session, db.Archive, db.Submission], db.PortraitSnapshot],
                portraits.ensure_snapshot,
            )
            make_snapshot(session, archive, sub).created_at = archive.created_at


def populate(factory: sessionmaker[Session], files: Path) -> dict[str, str]:
    create_accounts = cast(Callable[[sessionmaker[Session]], dict[str, str]], seed.seed)
    credentials = create_accounts(factory)
    encode = cast(Callable[[str], str], access.password_hash)
    with factory.begin() as session:
        staff = {u.username: u.id for u in session.scalars(select(db.User))}
        teacher = staff["teacher"]
        actor = db.User(
            username="__portrait_simulation__",
            name="模拟场景生成器",
            role="service",
            enabled=0,
            password_hash="disabled$disabled",
        )
        session.add(actor)
        for row in read_rows("students"):
            username = str(row.pop("username"))
            name = str(row.pop("name"))
            sid = str(row["user_id"])
            credentials[username] = secrets.token_urlsafe(16)
            session.add(
                db.User(
                    id=sid,
                    username=username,
                    name=name,
                    role="student",
                    password_hash=encode(credentials[username]),
                )
            )
            session.flush()
            session.add(db.StudentProfile(**row))
            for role in ("manager", "teacher"):
                session.add(
                    db.Supervision(
                        teacher_id=staff[role],
                        student_id=sid,
                        valid_from=str(row["year"])[:4] + "-09-01T00:00:00+00:00",
                    )
                )
        session.flush()
        rules: dict[str, Form] = {}
        for row in read_rows("tasks"):
            students = cast(list[str], row.pop("students"))
            task = db.Task(**row, reviewer_id=teacher, created_by=staff["manager"])
            session.add(task)
            session.flush()
            rules[task.id] = cast(Form, row["requirements"])
            session.add_all(
                db.Assignment(student_id=sid, task_id=task.id) for sid in students
            )
        materials = cast(list[Material], read_rows("materials"))
        versions = {m["version_id"]: m for m in materials}
        for m in materials:
            task_id = m["task_id"]
            add_material(
                session,
                files,
                m,
                versions,
                rules[task_id] if task_id else m["requirements"] or {},
                teacher,
                actor.id,
            )
        session.flush()
        entries = read_rows("entries")
        for linked in (False, True):
            for row in entries:
                if bool(row["plan_id"]) != linked:
                    continue
                creator = (
                    teacher if row.pop("author") == "teacher" else row["student_id"]
                )
                session.add(db.GrowthEntry(**row, created_by=creator))
            session.flush()
        for row in read_rows("followups"):
            session.add(db.WarningAction(**row, actor_id=teacher))
        session.add(
            db.Audit(
                actor_id=actor.id,
                action="simulation.cohort_loaded",
                object_id="portrait-review",
            )
        )
    return credentials


def build(target: Path) -> None:
    if target.exists():
        raise FileExistsError(f"已有审阅数据，拒绝覆盖 {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        root = Path(staging)
        files = root / "files"
        files.mkdir()
        connect = cast(
            Callable[[str], tuple[Engine, sessionmaker[Session]]], db.connect
        )
        engine, factory = connect("sqlite:///" + str(root / "review.db"))
        try:
            db.Base.metadata.create_all(engine)
            credentials = populate(factory, files)
            with (root / "accounts.json").open("x", encoding="utf-8") as out:
                os.chmod(out.name, 0o600)
                json.dump(credentials, out, indent=2)
        finally:
            engine.dispose()
        root.rename(target)


if __name__ == "__main__":
    build(REVIEW)
    print(f"已生成独立审阅库，登录信息见 {REVIEW / 'accounts.json'}")
