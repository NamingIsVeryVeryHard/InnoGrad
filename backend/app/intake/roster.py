"""Whole-batch identity resolution before any automatic profile changes."""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from ..mcp.contracts import STAFF, Arguments, Context
from .contracts import Material, Outcome
from .roster_read import (
    READ_ERRORS,
    AmbiguousHeader,
    Evidence,
    Piece,
    RosterProblem,
    read_material,
)
from .roster_store import (
    StudentIntakeIssue,
    add_sources,
    corrected_source,
    document_owner,
    remember_issue,
    unmatched_documents,
)
from .students import (
    PROFILE_FIELDS,
    CreateStudent,
    ListStudentRecords,
    Number,
    ProfileField,
    Student,
    StudentLocator,
    create_record,
    current_role,
    fill_profile,
    find_student,
    number_reserved,
    visible_students,
)

_MAX_FILES = 64
_MAX_BATCH_ROWS = 5000
_MAX_PERSON_FIELDS = 256
_EMPTY = ("", "未标注", "待补录", "--", "-")


class Assignment(Arguments):
    student_number: Number


@dataclass(frozen=True)
class Case:
    key: str
    number: str | None
    evidence: list[Evidence]
    preview: bool
    manual: bool = False

    def values(self, field: str) -> set[str]:
        return {item.value for item in self.evidence if item.field == field}

    @property
    def roster(self) -> bool:
        return any(item.method in ("csv", "xlsx") for item in self.evidence)

    def citations(
        self, reason: str, original: Student | None = None
    ) -> list[dict[str, object]]:
        before = original.view() if original else {}
        evidence: list[dict[str, object]] = []
        for reference in self.evidence:
            field = reference.field
            previous = before.get(field)
            decision = reason
            if (
                self.manual
                or field in ("unit", "teacher", "document")
                or reference.method in ("ocr", "unverified")
            ):
                decision = "reference_only"
            elif previous == reference.value:
                decision = "matches"
            elif field in PROFILE_FIELDS and reference.value in _EMPTY:
                decision = "blank"
            evidence.append(
                {
                    **reference.model_dump(exclude_none=True),
                    "original": previous,
                    "proposed": reference.value,
                    "reason": decision,
                }
            )
        return evidence

    def details(self, evidence: list[dict[str, object]]) -> dict[str, object]:
        return {
            "student_number": self.number,
            "file_ids": sorted({ref.file_id for ref in self.evidence}),
            "evidence": evidence,
            "preview": self.preview,
        }


def _file_key(piece: Piece) -> str:
    first = piece.evidence[0]
    if not piece.roster:
        return f"student-file:{first.sha256}"
    location = f"{first.sha256}/{first.sheet}/{first.row}"
    return "student-row:" + sha256(location.encode()).hexdigest()


def _parse_batch(
    ctx: Context, materials: list[Material]
) -> tuple[list[Piece], list[Outcome]]:
    if (
        len(materials) > _MAX_FILES
        or sum(file.size for file in materials) > 64 * 1024 * 1024
    ):
        raise HTTPException(413, "单批学生档案最多 64 份文件、共 64 MiB")
    seen: set[str] = set()
    pieces: list[Piece] = []
    errors: list[Outcome] = []
    for material in sorted(materials, key=lambda item: (item.sha256, item.file_id)):
        if material.sha256 in seen:
            continue
        seen.add(material.sha256)
        try:
            parsed = read_material(ctx.root, material)
        except AmbiguousHeader as exc:
            errors.append(
                Outcome(
                    f"student-header:{material.sha256}",
                    "needs_input",
                    str(exc),
                    {"file_id": material.file_id, "reason": "ambiguous_header"},
                )
            )
        except READ_ERRORS as exc:
            # ZIP, XML and CSV decoders have different exception types. Never echo a path or raw XML.
            message = (
                str(exc)
                if isinstance(exc, RosterProblem)
                else "名单或材料无法解析，请检查文件格式和内容"
            )
            errors.append(
                Outcome(
                    f"student-file:{material.sha256}",
                    "failed",
                    message,
                    {"file_id": material.file_id, "reason": "invalid_file"},
                )
            )
        else:
            pieces.extend(parsed)
            if len(pieces) > _MAX_BATCH_ROWS:
                raise HTTPException(413, "单批学生档案行数超过 5000，请拆分名单")
    return pieces, errors


def _review(
    ctx: Context,
    case: Case,
    reason: str,
    message: str,
    student: Student | None = None,
    candidates: list[dict[str, object]] | None = None,
) -> Outcome:
    data = case.details(case.citations("review", student))
    data["reason"] = reason
    if student:
        data.update(student_id=student.id, version=student.version)
    if candidates is not None:
        data["candidates"] = candidates
    if reason in ("identify", "await_roster"):
        data["missing"] = ["student_number"]
    if not case.preview:
        if current_role(ctx) != "manager":
            raise HTTPException(403, "管理权限已失效")
        issue_id, created = remember_issue(
            ctx, case.key, reason, case.number, case.evidence
        )
        data["case_id"] = issue_id
        if not created:
            data["action"] = "existing_issue"
            return Outcome(case.key, "skipped", "相同材料已受理，请查看原待办", data)
    return Outcome(case.key, "needs_input", message, data)


def _proposal(case: Case) -> CreateStudent | None:
    fields: dict[str, str | None] = {"student_number": case.number}
    for field in ("name", *PROFILE_FIELDS):
        values = {
            ref.value
            for ref in case.evidence
            if ref.field == field
            and ref.method != "ocr"
            and (field == "name" or ref.value not in _EMPTY)
        }
        if len(values) > 1:
            return None
        if values:
            fields[field] = next(iter(values))
    return CreateStudent.model_validate(fields)


def _changes(
    student: Student, proposal: CreateStudent
) -> tuple[dict[ProfileField, str | None], list[str]]:
    updates: dict[ProfileField, str | None] = {}
    conflicts: list[str] = []
    for field, value in proposal.values().items():
        old = student.value(field)
        if value is None or value == old:
            continue
        if student.cleared(field) or (old is not None and old not in _EMPTY):
            conflicts.append(field)
        else:
            updates[field] = value
    return updates, conflicts


def _store(
    ctx: Context,
    case: Case,
    proposal: CreateStudent,
    student: Student | None,
    updates: dict[ProfileField, str | None],
) -> Outcome:
    number = proposal.student_number
    action = "created" if student is None else ("filled" if updates else "existing")
    evidence = case.citations(action, student)
    data = case.details(evidence)
    changed: list[str] = list(updates)
    if student is None:
        changed = ["student_number", "name"]
        changed.extend(
            field for field, value in proposal.values().items() if value is not None
        )
    data.update(name=proposal.name, action=action, changed=changed)
    if student is not None:
        data.update(student_id=student.id, version=student.version)
    if case.preview:
        return Outcome(case.key, "done", f"{number} {proposal.name} 已完成预览", data)
    if student is None:
        student = create_record(ctx, proposal)
    else:
        student = fill_profile(ctx, student, updates)
    if current_role(ctx) != "manager":
        raise HTTPException(403, "管理权限已失效")
    if case.manual:
        data["statement"] = {"actor_id": ctx.user.id, "student_number": number}
        for digest, first in sorted({ref.sha256: ref for ref in case.evidence}.items()):
            evidence.append(
                {
                    "field": "student_number",
                    "value": number,
                    "original": case.number if case.values("student_number") else None,
                    "proposed": number,
                    "quote": number,
                    "method": "statement",
                    "file_id": first.file_id,
                    "rule_version": first.rule_version,
                    "actor_id": ctx.user.id,
                    "sha256": digest,
                    "reason": "assigned",
                }
            )
    added = add_sources(ctx, student.id, evidence, case.evidence)
    if (
        action == "existing"
        and added
        and any(ref.method not in ("csv", "xlsx") for ref in case.evidence)
    ):
        action = "attached"
    data.update(
        student_id=student.id,
        version=student.version,
        sources_added=added,
        action=action,
    )
    summaries = {
        "created": "已建档",
        "filled": "已补齐空白字段",
        "existing": "已有相同档案",
        "attached": "已归集材料",
    }
    status = "skipped" if action == "existing" else "done"
    return Outcome(
        case.key, status, f"{number} {proposal.name} {summaries[action]}", data
    )


def _person(ctx: Context, case: Case, problem: str | None) -> Outcome:
    assert case.number is not None
    if problem:
        return _review(ctx, case, "invalid_row", problem)
    try:
        proposal = _proposal(case)
    except ValidationError:
        return _review(
            ctx, case, "invalid_fields", "学号、姓名或档案字段格式异常，请核对原件"
        )
    if proposal is None:
        return _review(
            ctx,
            case,
            "conflicting_sources",
            f"学号 {case.number} 对应多个姓名或字段值，请核对原件",
        )
    student = find_student(
        ctx, StudentLocator(student_number=case.number), lock=not case.preview
    )
    if student is None:
        if ctx.user.role != "manager" or number_reserved(ctx.session, case.number):
            return _review(
                ctx, case, "scope", "无法在当前范围确认此学生，请核对学号或授权"
            )
        if not case.roster:
            return _review(
                ctx,
                case,
                "await_roster",
                "该散件尚缺权威名单，请补交名单或指定已有档案",
            )
        return _store(ctx, case, proposal, None, {})
    if student.profile is None and student.account is not None:
        return _review(ctx, case, "missing_profile", "旧账号缺少学籍资料，请先核验学号")
    if student.name != proposal.name:
        return _review(
            ctx, case, "name_conflict", "档案姓名与材料不符，请核对学号和姓名", student
        )
    updates, conflicts = _changes(student, proposal)
    if conflicts:
        result = _review(
            ctx,
            case,
            "profile_conflict",
            "字段已有值或曾被人工清空，请核对后修改档案",
            student,
        )
        result.data["conflicts"] = conflicts
        return result
    return _store(ctx, case, proposal, student, updates)


def _group(ctx: Context, number: str, pieces: list[Piece], preview: bool) -> Outcome:
    evidence = [item for piece in pieces for item in piece.evidence]
    key = f"student:{number}"
    if len(evidence) > _MAX_PERSON_FIELDS:
        return Outcome(
            key,
            "needs_input",
            "单人材料超过 256 个字段，请拆分并核对重复行",
            {"student_number": number, "reason": "too_many_fields"},
        )
    problem = next((piece.problem for piece in pieces if piece.problem), None)
    case = Case(key, number, evidence, preview)
    pending: list[StudentIntakeIssue] = []
    if case.roster and not preview:
        seen = {item.sha256 for item in evidence}
        for issue in unmatched_documents(ctx, number):
            previous = [Evidence.model_validate(item) for item in issue.evidence]
            if len(evidence) + len(previous) > _MAX_PERSON_FIELDS:
                break
            if {ref.value for ref in previous if ref.field == "name"} != case.values(
                "name"
            ):
                continue
            evidence.extend(ref for ref in previous if ref.sha256 not in seen)
            seen.update(ref.sha256 for ref in previous)
            pending.append(issue)
    result = _person(ctx, case, problem)
    target = result.data.get("student_id")
    if (
        pending
        and isinstance(target, str)
        and result.data.get("action")
        in (
            "created",
            "filled",
            "existing",
            "attached",
        )
    ):
        for issue in pending:
            issue.resolved_id = target
        result.data["resolved_case_ids"] = [issue.id for issue in pending]
    return result


def _unassigned(
    ctx: Context,
    piece: Piece,
    preview: bool,
    planned: list[Outcome],
) -> Outcome:
    number = piece.number
    case = Case(
        _file_key(piece),
        number if number and len(number) <= 100 else None,
        piece.evidence,
        preview,
    )
    if piece.problem:
        return _review(ctx, case, "invalid_row", piece.problem)
    if piece.roster or (number is not None and case.number is None):
        return _review(ctx, case, "invalid_fields", "学号格式异常，请核对原件")
    reference = piece.evidence[0]
    prior = document_owner(ctx.session, reference.sha256)
    if prior is not None:
        student = find_student(ctx, StudentLocator(student_id=prior))
        if student is None:
            return _review(ctx, case, "scope", "请核对材料归属或当前授权")
        return Outcome(
            case.key,
            "skipped",
            "该材料已归档",
            {
                "student_id": student.id,
                "student_number": student.number,
                "action": "existing",
                "file_ids": [reference.file_id],
            },
        )
    names = case.values("name")
    matches: dict[str, dict[str, object]] = {}
    if len(names) == 1:
        name = next(iter(names))
        if 0 < len(name) <= 100:
            for candidate in visible_students(
                ctx, ListStudentRecords(name=name, limit=10)
            )[:10]:
                matches[candidate.number] = {
                    "student_id": candidate.id,
                    "student_number": candidate.number,
                    "name": candidate.name,
                }
            if preview:
                for outcome in planned:
                    number = outcome.data.get("student_number")
                    if (
                        outcome.status == "done"
                        and outcome.data.get("name") == name
                        and isinstance(number, str)
                    ):
                        matches.setdefault(
                            number, {"student_number": number, "name": name}
                        )
    return _review(
        ctx,
        case,
        "identify",
        "请提供材料所属学生的学号",
        candidates=[matches[key] for key in sorted(matches)[:10]],
    )


def process_materials(
    ctx: Context, materials: list[Material], preview: bool
) -> list[Outcome]:
    role = current_role(ctx)
    if role not in STAFF or (not preview and role != "manager"):
        raise HTTPException(403, "导入学生档案需要管理教师权限")
    pieces, results = _parse_batch(ctx, materials)
    groups: dict[str, list[Piece]] = defaultdict(list)
    unassigned: list[Piece] = []
    for piece in pieces:
        number = piece.number
        if (
            number is None
            or len(number) > 100
            or (
                not piece.roster
                and (
                    any(item.method != "native" for item in piece.evidence)
                    or not any(item.field == "name" for item in piece.evidence)
                )
            )
        ):
            unassigned.append(piece)
        else:
            groups[number].append(piece)
    if not preview:
        # sqlite3 legacy transactions otherwise release the first SAVEPOINT as an independent commit.
        connection = ctx.session.connection()
        driver = connection.connection.driver_connection
        if isinstance(driver, sqlite3.Connection) and not driver.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    for number, group in sorted(groups.items()):
        try:
            with ctx.session.begin_nested():
                outcome = _group(ctx, number, group, preview)
        except (HTTPException, StaleDataError) as exc:
            if isinstance(exc, HTTPException) and exc.status_code != 409:
                raise
            outcome = Outcome(
                f"student:{number}",
                "needs_input",
                "档案或归属已变化，请重新核对",
                {"student_number": number, "reason": "version_conflict"},
            )
        results.append(outcome)
    for piece in unassigned:
        results.append(_unassigned(ctx, piece, preview, results))
    return results


def resolve_material(ctx: Context, old: Outcome, answer: dict[str, object]) -> Outcome:
    if current_role(ctx) != "manager":
        raise HTTPException(403, "仅管理教师可确认材料归属")
    issue_id = old.data.get("case_id")
    if (
        old.status != "needs_input"
        or old.data.get("preview")
        or not isinstance(issue_id, str)
    ):
        raise HTTPException(409, "该项不是待确认的材料")
    try:
        number = Assignment.model_validate(answer).student_number
    except ValidationError as exc:
        raise HTTPException(422, "请仅提供有效的 student_number") from exc
    issue = ctx.session.scalar(
        select(StudentIntakeIssue)
        .where(
            StudentIntakeIssue.id == issue_id,
            StudentIntakeIssue.actor_id == ctx.user.id,
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )
    if issue is None:
        raise HTTPException(404, "材料不存在或无权访问")
    if issue.student_number and issue.student_number != number:
        raise HTTPException(409, "所选学号与原件不符")
    student = find_student(ctx, StudentLocator(student_number=number), lock=True)
    if student is None:
        raise HTTPException(404, "学生档案不存在或无权访问")
    if student.profile is None and student.account is not None:
        raise HTTPException(409, "旧账号缺少学籍资料，请先核验学号")
    if issue.resolved_id is not None and issue.resolved_id != student.id:
        raise HTTPException(409, "材料已归入其他学生档案")
    if issue.reason not in ("identify", "await_roster"):
        correction = (
            corrected_source(ctx, student.id, issue) if issue.student_number else None
        )
        if correction is None:
            raise HTTPException(409, "存在来源或字段冲突，请核对原件并补交更正资料")
        issue.resolved_id = student.id
        ctx.session.flush()
        return Outcome(
            old.key,
            "skipped",
            "已采用后续更正名单，原冲突材料已跳过",
            {
                "action": "superseded",
                "student_id": student.id,
                "student_number": number,
                "corrected_file_id": correction,
                "case_id": issue.id,
            },
        )
    case = Case(
        old.key,
        number,
        [Evidence.model_validate(item) for item in issue.evidence],
        False,
        True,
    )
    if case.values("name") and case.values("name") != {student.name}:
        raise HTTPException(409, "所选学生与材料姓名不符")
    # A human attribution establishes ownership only. OCR and inferred fields remain untrusted.
    proposal = CreateStudent(student_number=number, name=student.name)
    result = _store(ctx, case, proposal, student, {})
    issue.resolved_id = student.id
    result.data["case_id"] = issue.id
    ctx.session.flush()
    return result
