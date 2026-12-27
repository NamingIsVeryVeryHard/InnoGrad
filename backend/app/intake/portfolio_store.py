"""Assess, apply and precisely reverse portfolio imports.

A work owns a stable identity. Each student's view is assembled from the active
contributions linked to that student, so revoking one job never rewrites another's data.
Every function runs in the caller's transaction and leaves the commit to the caller.
"""

import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ..db import StudentProfile
from ..mcp.contracts import STAFF, Context
from .portfolio_db import (
    PortfolioAlias,
    PortfolioContribution,
    PortfolioProfileEffect,
    PortfolioWork,
)
from .portfolio_identity import (
    IDENTITY_FIELDS,
    PAPER_KINDS,
    PERSON_FIELDS,
    aliases,
    compatible,
    covers,
    label,
    merge,
    work_fields,
)
from .portfolio_types import Owner, Proposal
from .roster_store import StudentIntakeIssue, StudentRecordSource
from .students import (
    PROFILE_FIELDS,
    CreateStudent,
    ProfileField,
    Student,
    StudentLocator,
    StudentRecord,
    StudentRecordSupervision,
    create_record,
    current_role,
    fill_profile,
    find_student,
    materialize_student,
    number_reserved,
    timestamp,
)

_READY = ("create", "update")
_OWN_REVIEW = "conflict"
_BLANK = ("", "未标注", "待补录", "--", "-")
_CHANGED = "档案或成果已变化，请重新预览后再导入"
_CHUNK = 500


@dataclass
class _Known:
    kinds: set[str] = field(default_factory=set)
    fields: dict[str, str] = field(default_factory=dict)
    author_order: int | None = None

    def add(self, kind: str, fields: dict[str, str], order: int | None) -> None:
        self.kinds.add(kind)
        merge(self.fields, fields)
        if self.author_order is None:
            self.author_order = order

    def has(self, kind: str, fields: dict[str, str], order: int | None) -> bool:
        return (
            kind in self.kinds
            and (order is None or order == self.author_order)
            and all(
                key in self.fields and covers(key, self.fields[key], value)
                for key, value in fields.items()
            )
        )


@dataclass
class _Entry:
    proposal: Proposal
    fields: dict[str, str]
    aliases: set[str]
    group: str = ""


@dataclass
class _Snapshot:
    students: dict[str, Student | None]
    works: dict[str, str]
    contributions: dict[str, list[PortfolioContribution]]


@dataclass
class _Assessment:
    proposals: list[Proposal]
    groups: dict[int, str]
    snapshot: _Snapshot


def _staff(ctx: Context) -> None:
    if current_role(ctx) not in STAFF:
        raise HTTPException(403, "仅导师或管理教师可办理档案导入")


def _review(proposal: Proposal, reason: str) -> Proposal:
    return proposal.model_copy(
        update={"action": "review", "reason": reason, "revision": _OWN_REVIEW}
    )


def _assessable(proposal: Proposal) -> bool:
    if proposal.action == "review":
        return (
            proposal.revision == _OWN_REVIEW
            and proposal.problem is None
            and bool(proposal.students)
        )
    return proposal.action in ("create", "update", "duplicate")


def _chunks(values: Iterable[str]) -> list[list[str]]:
    ordered = sorted(set(values))
    return [ordered[at : at + _CHUNK] for at in range(0, len(ordered), _CHUNK)]


def _students(
    ctx: Context, numbers: Iterable[str], *, lock: bool
) -> dict[str, Student | None]:
    found: dict[str, Student | None] = {}
    for number in sorted(set(numbers)):
        try:
            locator = StudentLocator(student_number=number)
        except ValidationError:
            found[number] = None
        else:
            found[number] = find_student(ctx, locator, lock=lock)
    return found


def _claimed(ctx: Context, keys: Iterable[str]) -> dict[str, str]:
    claimed: dict[str, str] = {}
    for chunk in _chunks(keys):
        rows = ctx.session.execute(
            select(PortfolioAlias.alias, PortfolioAlias.work_id).where(
                PortfolioAlias.alias.in_(chunk)
            )
        )
        claimed.update((alias, work_id) for alias, work_id in rows)
    return claimed


def _lock_works(ctx: Context, work_ids: Iterable[str]) -> None:
    for chunk in _chunks(work_ids):
        _ = ctx.session.execute(
            select(PortfolioWork.id)
            .where(PortfolioWork.id.in_(chunk))
            .order_by(PortfolioWork.id)
            .with_for_update()
        ).all()


def _active(
    ctx: Context, work_ids: Iterable[str]
) -> dict[str, list[PortfolioContribution]]:
    rows: dict[str, list[PortfolioContribution]] = defaultdict(list)
    for chunk in _chunks(work_ids):
        for row in ctx.session.scalars(
            select(PortfolioContribution)
            .where(
                PortfolioContribution.work_id.in_(chunk),
                PortfolioContribution.revoked_at.is_(None),
            )
            .order_by(PortfolioContribution.created_at, PortfolioContribution.id)
            .execution_options(populate_existing=True)
        ):
            rows[row.work_id].append(row)
    return rows


def _snapshot(
    ctx: Context, proposals: Sequence[Proposal], entries: Sequence[_Entry], lock: bool
) -> _Snapshot:
    students = _students(
        ctx,
        (owner.student_number for item in proposals for owner in item.students),
        lock=lock,
    )
    keys = {alias for entry in entries for alias in entry.aliases}
    if lock:
        _lock_works(ctx, _claimed(ctx, keys).values())
    works = _claimed(ctx, keys)
    return _Snapshot(students, works, _active(ctx, works.values()))


def _revision(proposal: Proposal, entry: _Entry | None, state: _Snapshot) -> str:
    people: list[object] = []
    for owner in proposal.students:
        student = state.students[owner.student_number]
        cleared = student.record.manually_cleared if student and student.record else ""
        people.append(
            [
                owner.student_number,
                owner.author_order,
                student.view() if student else None,
                cleared,
            ]
        )
    linked: list[object] = []
    if entry is not None:
        numbers = {owner.student_number for owner in proposal.students}
        for work_id in sorted(
            {state.works[key] for key in entry.aliases if key in state.works}
        ):
            rows = state.contributions.get(work_id, [])
            linked.append(
                [
                    work_id,
                    sorted(row.id for row in rows if row.student_number in numbers),
                ]
            )
    content = [proposal.kind, proposal.title, proposal.fields, people, linked]
    return sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def _owner_problem(
    ctx: Context, proposal: Proposal, state: _Snapshot, incoming: set[str]
) -> str:
    owners = proposal.students
    if len({owner.student_number for owner in owners}) != len(owners):
        return "同一学生被重复关联，请核对归属"
    orders = [owner.author_order for owner in owners if owner.author_order is not None]
    if len(set(orders)) != len(orders):
        return "多名学生的署名顺序相同，请核对作者"
    for owner in owners:
        student = state.students[owner.student_number]
        if student is None:
            if owner.student_id is not None or number_reserved(
                ctx.session, owner.student_number
            ):
                return "无法在当前范围确认此学生，请核对学号或授权"
            if owner.student_number not in incoming:
                return f"学号 {owner.student_number} 尚未建档，请先处理名单"
        elif student.name != owner.name:
            return f"学号 {owner.student_number} 的姓名与档案不一致，请核对归属"
        elif owner.student_id not in (
            None,
            student.id,
            student.account.id if student.account else None,
        ):
            return "学生档案已变化，请重新匹配"
    return ""


def _roster_values(proposal: Proposal) -> CreateStudent:
    owner = proposal.students[0]
    return CreateStudent.model_validate(
        {
            "student_number": owner.student_number,
            "name": owner.name,
            **{
                key: value
                for key in PROFILE_FIELDS
                if (value := proposal.fields.get(key, "").strip()) not in _BLANK
            },
        }
    )


def _given(values: CreateStudent) -> dict[ProfileField, str]:
    return {key: value for key, value in values.values().items() if value is not None}


def _profile_change(
    student: Student, given: dict[ProfileField, str]
) -> tuple[dict[ProfileField, str | None], list[str]]:
    updates: dict[ProfileField, str | None] = {}
    conflicts: list[str] = []
    for key, value in given.items():
        old = student.value(key)
        if old == value:
            continue
        if student.cleared(key):
            conflicts.append(f"{label(key)}已被人工清空，材料为“{value}”")
        elif old is not None and old not in _BLANK:
            conflicts.append(f"{label(key)}已有“{old}”，材料为“{value}”")
        else:
            updates[key] = value
    return updates, conflicts


def _assess_rosters(
    ctx: Context, proposals: list[Proposal], indexes: list[int], state: _Snapshot
) -> set[str]:
    manager = current_role(ctx) == "manager"
    batches: dict[str, list[tuple[int, dict[ProfileField, str]]]] = defaultdict(list)
    for index in indexes:
        proposal = proposals[index]
        if len(proposal.students) != 1:
            proposals[index] = _review(proposal, "每行名单只能对应一名学生，请核对")
            continue
        try:
            values = _roster_values(proposal)
        except ValidationError:
            proposals[index] = _review(
                proposal, "学号、姓名或档案字段格式异常，请核对原件"
            )
            continue
        batches[values.student_number].append((index, _given(values)))
    incoming: set[str] = set()
    for number, rows in batches.items():
        names = {proposals[index].students[0].name for index, _ in rows}
        differing = [
            label(key)
            for key in PROFILE_FIELDS
            if len({given[key] for _, given in rows if key in given}) > 1
        ]
        if len(names) > 1:
            differing.insert(0, "姓名")
        if differing:
            reason = f"本批名单中学号 {number} 的{'、'.join(differing)}不一致，请核对"
            for index, _ in rows:
                proposals[index] = _review(proposals[index], reason)
            continue
        student = state.students[number]
        problem = _owner_problem(ctx, proposals[rows[0][0]], state, {number})
        if not problem and student is None and not manager:
            problem = "仅管理教师可以新建学生档案"
        known: dict[ProfileField, str] = {}
        for index, given in rows:
            proposal = proposals[index]
            if problem:
                proposals[index] = _review(proposal, problem)
                continue
            if student is None:
                fresh = {key for key in given if key not in known}
                action = "create" if number not in incoming else "update"
                if action == "update" and not fresh:
                    action = "duplicate"
                incoming.add(number)
            else:
                updates, conflicts = _profile_change(student, given)
                if conflicts:
                    proposals[index] = _review(
                        proposal,
                        "；".join(conflicts) + "。已有信息未覆盖，请核对后补正或跳过",
                    )
                    continue
                action = "update" if set(updates) - set(known) else "duplicate"
                if action == "update" and not manager:
                    proposals[index] = _review(proposal, "仅管理教师可以补充学籍字段")
                    continue
            known.update(given)
            proposals[index] = proposal.model_copy(
                update={
                    "action": action,
                    "reason": "学籍信息已登记" if action == "duplicate" else "",
                }
            )
    return incoming


def _components(entries: dict[int, _Entry], state: _Snapshot) -> dict[str, list[int]]:
    parents: dict[str, str] = {}

    def root(node: str) -> str:
        _ = parents.setdefault(node, node)
        while parents[node] != node:
            parents[node] = parents[parents[node]]
            node = parents[node]
        return node

    for index, entry in entries.items():
        for alias in sorted(entry.aliases):
            parents[root(alias)] = root(f"item:{index}")
            if alias in state.works:
                parents[root(alias)] = root(f"work:{state.works[alias]}")
    groups: dict[str, list[int]] = defaultdict(list)
    for index, entry in entries.items():
        entry.group = root(f"item:{index}")
        groups[entry.group].append(index)
    return groups


def _batch_conflicts(entries: Sequence[_Entry]) -> list[str]:
    conflicts: list[str] = []
    values: dict[str, list[str]] = defaultdict(list)
    orders: dict[str, set[int]] = defaultdict(set)
    for entry in entries:
        for key, value in entry.fields.items():
            values[key].append(value)
        for owner in entry.proposal.students:
            if owner.author_order is not None:
                orders[owner.student_number].add(owner.author_order)
    for key, found in values.items():
        if any(
            not compatible(key, first, second)
            for at, first in enumerate(found)
            for second in found[at + 1 :]
        ):
            conflicts.append(label(key))
    if any(len(found) > 1 for found in orders.values()):
        conflicts.append(label("author_order"))
    return conflicts


def _stored_conflicts(
    entry: _Entry, known: dict[str, _Known], rows: list[PortfolioContribution]
) -> list[str]:
    conflicts: dict[str, str] = {}
    for owner in entry.proposal.students:
        old = known.get(owner.student_number)
        if old is None:
            continue
        for key, value in entry.fields.items():
            if key in old.fields and not compatible(key, old.fields[key], value):
                conflicts[key] = f"{label(key)}已有“{old.fields[key]}”，材料为“{value}”"
        if None not in (owner.author_order, old.author_order) and (
            owner.author_order != old.author_order
        ):
            conflicts["author_order"] = (
                f"{owner.name}的署名顺序已有第 {old.author_order} 位，"
                f"材料为第 {owner.author_order} 位"
            )
    for key in IDENTITY_FIELDS:
        if (
            key in entry.fields
            and key not in conflicts
            and any(
                key in row.fields
                and not compatible(key, row.fields[key], entry.fields[key])
                for row in rows
            )
        ):
            conflicts[key] = f"{label(key)}与同一成果的已有登记不一致"
    return list(conflicts.values())


def _assess_group(
    proposals: list[Proposal],
    indexes: list[int],
    entries: dict[int, _Entry],
    state: _Snapshot,
) -> None:
    group = [entries[index] for index in indexes]
    work_ids = {
        state.works[key]
        for entry in group
        for key in entry.aliases
        if key in state.works
    }
    problem = ""
    if len(work_ids) > 1:
        problem = "材料同时对应多项已有成果，请核对标题、作者或 DOI"
    elif differing := _batch_conflicts(group):
        problem = f"本批材料中同一成果的{'、'.join(differing)}不一致，请核对"
    if problem:
        for index in indexes:
            proposals[index] = _review(proposals[index], problem)
        return
    rows = [row for ident in work_ids for row in state.contributions.get(ident, [])]
    known: dict[str, _Known] = {}
    for row in rows:
        known.setdefault(row.student_number, _Known()).add(
            row.kind, row.fields, row.author_order
        )
    started = False
    for index, entry in zip(indexes, group, strict=True):
        proposal = entry.proposal
        if conflicts := _stored_conflicts(entry, known, rows):
            proposals[index] = _review(
                proposal, "；".join(conflicts) + "。已有信息未覆盖，请核对后补正或跳过"
            )
            continue
        owners = proposal.students
        linked = any(owner.student_number in known for owner in owners)
        if all(
            owner.student_number in known
            and known[owner.student_number].has(
                proposal.kind, entry.fields, owner.author_order
            )
            for owner in owners
        ):
            action, reason = "duplicate", "相同成果已登记"
        elif linked or started:
            action, reason = "update", "将补充到同一成果"
        else:
            action, reason = "create", ""
        started = True
        for owner in owners:
            known.setdefault(owner.student_number, _Known()).add(
                proposal.kind, entry.fields, owner.author_order
            )
        proposals[index] = proposal.model_copy(
            update={"action": action, "reason": reason}
        )


def _refresh(proposal: Proposal, state: _Snapshot) -> Proposal:
    owners: list[Owner] = []
    for owner in proposal.students:
        student = state.students[owner.student_number]
        owners.append(
            owner.model_copy(
                update={"student_id": student.id, "version": student.version}
            )
            if student
            else owner
        )
    return proposal.model_copy(update={"students": owners})


def _profile_fills(
    proposals: list[Proposal], state: _Snapshot
) -> dict[str, dict[str, str]]:
    roster_fields: set[tuple[str, ProfileField]] = set()
    sources: dict[tuple[str, ProfileField], dict[str, str]] = defaultdict(dict)
    for item in proposals:
        if item.action not in _READY or len(item.students) != 1:
            continue
        owner = item.students[0]
        number = owner.student_number
        if item.kind == "roster":
            roster_fields.update((number, key) for key in _given(_roster_values(item)))
            continue
        if (
            item.kind not in ("resume", "proposal", "progress")
            or item.weak_identity
            or item.fields.get("student_number") != number
            or item.fields.get("name") != owner.name
        ):
            continue
        try:
            values = _given(_roster_values(item))
        except ValidationError:
            continue
        student = state.students[number]
        for key, value in values.items():
            if student and (
                student.cleared(key) or (student.value(key) or "") not in _BLANK
            ):
                continue
            sources[number, key][item.key] = value

    fills: dict[str, dict[str, str]] = defaultdict(dict)
    for (number, key), options in sources.items():
        if (number, key) in roster_fields or len(set(options.values())) != 1:
            continue
        source = min(options)
        fills[source][key] = options[source]
    return fills


def _assess(ctx: Context, given: list[Proposal], *, lock: bool = False) -> _Assessment:
    proposals = list(given)
    active = [index for index, item in enumerate(proposals) if _assessable(item)]
    entries: dict[int, _Entry] = {}
    rosters: list[int] = []
    for index in active:
        proposal = proposals[index]
        if not proposal.students:
            proposals[index] = _review(proposal, "请先确认材料对应的学生")
        elif proposal.kind == "roster":
            rosters.append(index)
        elif proposal.kind == "unknown":
            proposals[index] = _review(proposal, "请先确认材料类型")
        elif not (fields := work_fields(proposal))["title"].strip():
            proposals[index] = _review(proposal, "材料缺少标题，请核对原件")
        else:
            entries[index] = _Entry(proposal, fields, aliases(proposal, fields))
    state = _snapshot(
        ctx, [proposals[index] for index in active], list(entries.values()), lock
    )
    incoming = _assess_rosters(ctx, proposals, rosters, state)
    for index in list(entries):
        if problem := _owner_problem(ctx, proposals[index], state, incoming):
            proposals[index] = _review(proposals[index], problem)
            del entries[index]
    for indexes in _components(entries, state).values():
        _assess_group(proposals, indexes, entries, state)
    fills = _profile_fills(proposals, state) if current_role(ctx) == "manager" else {}
    for index in active:
        proposal = proposals[index]
        if proposal.action != "review":
            proposals[index] = _refresh(proposal, state).model_copy(
                update={
                    "revision": _revision(proposal, entries.get(index), state),
                    "profile_updates": fills.get(proposal.key, {}),
                }
            )
    groups = {index: entry.group for index, entry in entries.items()}
    return _Assessment(proposals, groups, state)


def preview(ctx: Context, proposals: list[Proposal]) -> list[Proposal]:
    """Reassess the whole batch without writing. Order, keys and length are preserved."""
    _staff(ctx)
    return _assess(ctx, proposals).proposals


def _evidence(
    proposal: Proposal, owner: Owner | None = None
) -> list[dict[str, object]]:
    others = [
        value
        for other in proposal.students
        if owner is not None and other.student_number != owner.student_number
        for value in (other.student_number, other.name)
    ]
    return [
        item.model_dump(exclude_none=True)
        for item in proposal.evidence
        if item.field not in PERSON_FIELDS
        or not any(value in item.quote for value in others)
    ]


def _raw(row: StudentRecord | StudentProfile, key: ProfileField) -> str | None:
    values: dict[ProfileField, str | None] = {
        "year": row.year,
        "degree": row.degree,
        "major": row.major,
        "direction": row.direction,
        "stage": row.stage,
    }
    return values[key]


def _apply_roster(
    ctx: Context, job_id: str, proposal: Proposal, student: Student | None
) -> Student:
    values = _roster_values(proposal)
    created = student is None
    before: dict[str, dict[str, str | None]] = {}
    after: dict[str, str] = {}
    if student is None:
        student = create_record(ctx, values)
        after = {"name": values.name, **_given(values)}
    else:
        student = materialize_student(ctx, student)
        assert student.record is not None
        updates, conflicts = _profile_change(student, _given(values))
        if conflicts:
            raise HTTPException(409, _CHANGED)
        for key, value in updates.items():
            assert value is not None
            before[key] = {"record": _raw(student.record, key)}
            if student.profile is not None:
                before[key]["profile"] = _raw(student.profile, key)
            after[key] = value
        student = fill_profile(ctx, student, updates)
    ctx.session.add(
        PortfolioProfileEffect(
            id=str(uuid4()),
            student_id=student.id,
            student_number=student.number,
            job_id=job_id,
            item_key=proposal.key,
            actor_id=ctx.user.id,
            file_id=proposal.file_id,
            sha256=proposal.sha256,
            created=created,
            before=before,
            after=after,
            evidence=_evidence(proposal),
            created_at=timestamp(),
        )
    )
    return student


def _claim(ctx: Context, wanted: dict[str, str]) -> None:
    insert = (
        pg_insert
        if ctx.session.get_bind().dialect.name == "postgresql"
        else sqlite_insert
    )
    for alias, work_id in sorted(wanted.items()):
        written = ctx.session.scalar(
            insert(PortfolioAlias)
            .values(alias=alias, work_id=work_id)
            .on_conflict_do_nothing()
            .returning(PortfolioAlias.alias)
        )
        if written is None and _claimed(ctx, [alias]).get(alias) != work_id:
            raise HTTPException(409, _CHANGED)


def apply(ctx: Context, job_id: str, proposals: list[Proposal]) -> None:
    """Write every ready proposal, or raise and let the caller roll back."""
    _staff(ctx)
    ready = [item for item in proposals if item.action in _READY]
    if not ready:
        return
    assessed = _assess(ctx, ready, lock=True)
    for old, new in zip(ready, assessed.proposals, strict=True):
        if (
            new.action not in _READY
            or not old.revision
            or old.revision != new.revision
            or old.profile_updates != new.profile_updates
        ):
            raise HTTPException(409, _CHANGED)
    students = assessed.snapshot.students
    for proposal in ready:
        if proposal.kind == "roster":
            number = proposal.students[0].student_number
            students[number] = _apply_roster(ctx, job_id, proposal, students[number])
    for proposal in ready:
        if proposal.profile_updates:
            number = proposal.students[0].student_number
            profile = proposal.model_copy(update={"fields": proposal.profile_updates})
            students[number] = _apply_roster(ctx, job_id, profile, students[number])
    ctx.session.flush()

    prepared = {
        index: (fields := work_fields(ready[index]), aliases(ready[index], fields))
        for index in assessed.groups
    }
    works: dict[str, str] = {}
    for index, (_, keys) in prepared.items():
        for key in keys:
            if key in assessed.snapshot.works:
                works[assessed.groups[index]] = assessed.snapshot.works[key]
    for group in assessed.groups.values():
        if group not in works:
            works[group] = str(uuid4())
            ctx.session.add(PortfolioWork(id=works[group], created_at=timestamp()))
    ctx.session.flush()
    _claim(
        ctx,
        {
            key: works[assessed.groups[index]]
            for index, (_, keys) in prepared.items()
            for key in keys
        },
    )
    for index, (fields, keys) in prepared.items():
        proposal = ready[index]
        for owner in proposal.students:
            student = students[owner.student_number]
            if student is None:
                raise HTTPException(409, _CHANGED)
            student = materialize_student(ctx, student)
            students[owner.student_number] = student
            ctx.session.add(
                PortfolioContribution(
                    id=str(uuid4()),
                    work_id=works[assessed.groups[index]],
                    student_id=student.id,
                    student_number=owner.student_number,
                    job_id=job_id,
                    item_key=proposal.key,
                    actor_id=ctx.user.id,
                    file_id=proposal.file_id,
                    sha256=proposal.sha256,
                    kind=proposal.kind,
                    title=fields["title"],
                    author_order=owner.author_order,
                    fields=fields,
                    evidence=_evidence(proposal, owner),
                    aliases=sorted(keys),
                    created_at=timestamp(),
                )
            )
    ctx.session.flush()
    _staff(ctx)


def _release_aliases(ctx: Context, work_ids: set[str]) -> None:
    active = _active(ctx, work_ids)
    for work_id in sorted(work_ids):
        supported = {key for row in active.get(work_id, []) for key in row.aliases}
        claimed = ctx.session.scalars(
            select(PortfolioAlias.alias).where(PortfolioAlias.work_id == work_id)
        ).all()
        for chunk in _chunks(set(claimed) - supported):
            _ = ctx.session.execute(
                delete(PortfolioAlias).where(PortfolioAlias.alias.in_(chunk))
            )


def _untouched(
    ctx: Context, student: Student, effects: list[PortfolioProfileEffect]
) -> bool:
    record = student.record
    if record is None or record.user_id is not None or record.manually_cleared:
        return False
    expected = {key: value for effect in effects for key, value in effect.after.items()}
    if record.name != expected.get("name") or any(
        _raw(record, key) != expected.get(key) for key in PROFILE_FIELDS
    ):
        return False
    job_id = effects[0].job_id
    links = ctx.session.scalars(
        select(StudentRecordSupervision)
        .where(StudentRecordSupervision.student_id == record.id)
        .execution_options(populate_existing=True)
    ).all()
    if [(link.teacher_id, link.valid_to) for link in links] != [(ctx.user.id, None)]:
        return False
    return not any(
        ctx.session.scalar(query.limit(1))
        for query in (
            select(PortfolioContribution.id).where(
                PortfolioContribution.student_id == record.id,
                PortfolioContribution.revoked_at.is_(None),
            ),
            select(PortfolioProfileEffect.id).where(
                PortfolioProfileEffect.student_id == record.id,
                PortfolioProfileEffect.job_id != job_id,
                PortfolioProfileEffect.reverted_at.is_(None),
            ),
            select(StudentRecordSource.id).where(
                StudentRecordSource.student_id == record.id
            ),
            select(StudentIntakeIssue.id).where(
                StudentIntakeIssue.resolved_id == record.id
            ),
        )
    )


def _remove_student(ctx: Context, student_id: str) -> None:
    _ = ctx.session.execute(
        update(PortfolioContribution)
        .where(PortfolioContribution.student_id == student_id)
        .values(student_id=None)
    )
    _ = ctx.session.execute(
        delete(StudentRecordSupervision).where(
            StudentRecordSupervision.student_id == student_id
        )
    )
    _ = ctx.session.execute(delete(StudentRecord).where(StudentRecord.id == student_id))


def _restore_fields(
    ctx: Context, student: Student, effect: PortfolioProfileEffect
) -> tuple[int, int]:
    record = student.record
    assert record is not None
    later = ctx.session.scalars(
        select(PortfolioProfileEffect).where(
            PortfolioProfileEffect.student_id == effect.student_id,
            PortfolioProfileEffect.job_id != effect.job_id,
            PortfolioProfileEffect.created_at > effect.created_at,
            PortfolioProfileEffect.reverted_at.is_(None),
        )
    ).all()
    restored = preserved = 0
    for key in PROFILE_FIELDS:
        if key not in effect.after:
            continue
        if student.value(key) != effect.after[key] or any(
            key in row.after for row in later
        ):
            preserved += 1
            continue
        old = effect.before[key]
        setattr(record, key, old["record"])
        if student.profile is not None:
            blank = "未标注" if key == "degree" else ""
            setattr(student.profile, key, old.get("profile") or blank)
        restored += 1
    return restored, preserved


def rollback(ctx: Context, job_id: str) -> dict[str, int]:
    """Reverse this job's surviving effects and keep receipts and later work."""
    _staff(ctx)
    contributions = ctx.session.scalars(
        select(PortfolioContribution)
        .where(
            PortfolioContribution.job_id == job_id,
            PortfolioContribution.revoked_at.is_(None),
        )
        .execution_options(populate_existing=True)
    ).all()
    effects = ctx.session.scalars(
        select(PortfolioProfileEffect)
        .where(
            PortfolioProfileEffect.job_id == job_id,
            PortfolioProfileEffect.reverted_at.is_(None),
        )
        .order_by(PortfolioProfileEffect.created_at, PortfolioProfileEffect.id)
        .execution_options(populate_existing=True)
    ).all()
    if any(row.actor_id != ctx.user.id for row in (*contributions, *effects)):
        raise HTTPException(403, "仅导入人可以撤销本批变更")
    students = _students(
        ctx, (row.student_number for row in (*contributions, *effects)), lock=True
    )
    counts = {"contributions": 0, "students": 0, "fields": 0, "preserved": 0}
    now = timestamp()
    touched = {row.work_id for row in contributions}
    _lock_works(ctx, touched)
    for row in contributions:
        if students[row.student_number] is None:
            counts["preserved"] += 1
        else:
            row.revoked_at = now
            counts["contributions"] += 1
    ctx.session.flush()
    _release_aliases(ctx, touched)

    by_student: dict[str, list[PortfolioProfileEffect]] = defaultdict(list)
    for effect in effects:
        by_student[effect.student_number].append(effect)
    for number, rows in sorted(by_student.items()):
        student = students[number]
        if student is None or student.record is None:
            counts["preserved"] += len(rows)
            continue
        if any(row.created for row in rows):
            if _untouched(ctx, student, rows):
                _remove_student(ctx, student.record.id)
                counts["students"] += 1
            else:
                counts["preserved"] += 1
        else:
            for row in reversed(rows):
                restored, preserved = _restore_fields(ctx, student, row)
                counts["fields"] += restored
                counts["preserved"] += preserved
        for row in rows:
            row.reverted_at = now
    ctx.session.flush()
    _staff(ctx)
    return counts


def _item(work_id: str, rows: list[PortfolioContribution]) -> dict[str, object]:
    known = _Known()
    for row in rows:
        known.add(row.kind, row.fields, row.author_order)
    kind = rows[0].kind
    if kind in PAPER_KINDS:
        kind = "paper" if "paper" in known.kinds else "acceptance"
    return {
        "record_id": work_id,
        "kind": kind,
        "title": known.fields.get("title", rows[0].title),
        "fields": known.fields,
        "author_order": known.author_order,
        "evidence": [
            {**item, "file_id": row.file_id} for row in rows for item in row.evidence
        ],
        "sources": [
            {
                "job_id": row.job_id,
                "file_id": row.file_id,
                "kind": row.kind,
                "created_at": row.created_at,
            }
            for row in rows
        ],
    }


def portfolio(
    ctx: Context, student: Student, offset: int, limit: int
) -> dict[str, object]:
    """The caller has already authorized this student. Newest works come first."""
    if student.record is None:
        return {"items": [], "next_offset": None}
    mine = (
        PortfolioContribution.student_id == student.record.id,
        PortfolioContribution.revoked_at.is_(None),
    )
    page = ctx.session.scalars(
        select(PortfolioContribution.work_id)
        .where(*mine)
        .group_by(PortfolioContribution.work_id)
        .order_by(
            func.max(PortfolioContribution.created_at).desc(),
            PortfolioContribution.work_id,
        )
        .offset(offset)
        .limit(limit + 1)
    ).all()
    rows: dict[str, list[PortfolioContribution]] = defaultdict(list)
    for row in ctx.session.scalars(
        select(PortfolioContribution)
        .where(*mine, PortfolioContribution.work_id.in_(page[:limit]))
        .order_by(PortfolioContribution.created_at, PortfolioContribution.id)
    ):
        rows[row.work_id].append(row)
    return {
        "items": [_item(work_id, rows[work_id]) for work_id in page[:limit]],
        "next_offset": offset + limit if len(page) > limit else None,
    }
