from collections import defaultdict
from collections.abc import Iterable

from fastapi import HTTPException
from pydantic import ValidationError

from ..mcp.contracts import Context
from .paper_evidence import doi, names
from .portfolio_types import Owner, Proposal
from .students import CreateStudent, matching_students, number_reserved


def _authors(item: Proposal) -> list[str]:
    if item.kind not in ("paper", "acceptance"):
        return []
    return names(item.fields.get("authors", ""))


def _active(items: list[Proposal]) -> list[Proposal]:
    return [
        item for item in items if item.action not in ("skip", "applied", "rolled_back")
    ]


def _roster(ctx: Context, items: list[Proposal]) -> dict[str, Owner]:
    people: dict[str, Owner] = {}
    reserved: set[str] = set()
    declared: dict[str, set[str]] = defaultdict(set)
    numbers: set[str] = set()
    students: set[str] = set()
    for item in items:
        number = item.fields.get("student_number")
        name = item.fields.get("name")
        if number:
            numbers.update(number.split("、"))
        if name:
            students.update(name.split("、"))
        numbers.update(item.confirmed_numbers)
        students.update(_authors(item))
        if (
            item.kind == "roster"
            and not item.problem
            and not item.weak_identity
            and number
            and name
        ):
            declared[number].add(name)

    for student in matching_students(ctx, numbers, students):
        number = student.number
        if number in people:
            reserved.add(number)
        people[number] = Owner(
            student_number=number,
            name=student.name,
            student_id=student.id,
            version=student.version,
        )
    for number, labels in declared.items():
        if number in people or len(labels) != 1 or ctx.user.role != "manager":
            continue
        try:
            profile = CreateStudent(student_number=number, name=next(iter(labels)))
        except ValidationError:
            continue
        if not number_reserved(ctx.session, profile.student_number):
            people[number] = Owner(student_number=number, name=profile.name)
    for number in reserved:
        people.pop(number, None)
    return people


def _with_order(people: Iterable[Owner], authors: list[str]) -> list[Owner]:
    result: list[Owner] = []
    for student in people:
        if authors.count(student.name) == 1:
            student = student.model_copy(
                update={"author_order": authors.index(student.name) + 1}
            )
        result.append(student)
    return result


def _identify(
    item: Proposal, people: dict[str, Owner], by_name: dict[str, list[Owner]]
) -> None:
    numbers = list(filter(None, item.fields.get("student_number", "").split("、")))
    labels = list(filter(None, item.fields.get("name", "").split("、")))
    authors = _authors(item)
    candidates: dict[str, Owner] = {}
    if numbers:
        for number in numbers:
            owner = people.get(number)
            if owner and (not labels or owner.name in labels):
                candidates[number] = owner
    else:
        for label in labels or authors:
            for student in by_name.get(label, []):
                candidates[student.student_number] = student
    item.candidates = _with_order(candidates.values(), authors)[:20]
    if item.kind == "unknown" or item.problem:
        item.reason = item.problem or "请核对材料类型并补充可在原文中定位的字段"
        return
    if item.kind == "roster" and (len(labels) != 1 or len(numbers) != 1):
        item.reason = "名单须逐行提供单个学号和姓名，请核对原件"
        return
    if item.confirmed_numbers:
        selected: list[Owner] = []
        for student_number in item.confirmed_numbers:
            owner = people.get(student_number)
            if not owner:
                raise HTTPException(403, "指定的学号不在当前指导范围或本批有效名单内")
            if (numbers and student_number not in numbers) or (
                labels and owner.name not in labels
            ):
                raise HTTPException(409, "所选学生与材料中的学号或姓名不符")
            if authors and owner.name not in authors and candidates:
                raise HTTPException(409, "所选学生不在材料的署名中")
            selected.append(owner)
        if len(selected) > 1 and item.kind not in (
            "paper",
            "acceptance",
            "award",
            "practice",
        ):
            raise HTTPException(422, "此类材料仅能关联一名学生")
        item.students = _with_order(selected, authors)
    elif item.weak_identity:
        item.reason = "身份信息需核实，请确认学号"
        return
    elif numbers and not candidates:
        item.reason = "请核对学号、姓名、指导范围或补交名单"
        return
    elif max(len(candidates), len(labels), len(numbers)) > 1:
        item.reason = "请核对同名学生或多名作者，选择本次登记的学号"
        return
    elif (
        authors
        and candidates
        and not any(person.name in authors for person in candidates.values())
    ):
        item.reason = "学号与论文署名不一致，请核对作者或材料"
        return
    elif len(candidates) == 1:
        item.students = item.candidates
    else:
        item.reason = "请指定材料所属学生的学号"
        return
    item.action = "create"


def _match_letters(items: list[Proposal]) -> None:
    works: dict[str, dict[str, Owner]] = defaultdict(dict)
    for item in items:
        if item.kind == "paper" and item.action in ("create", "applied"):
            key = doi(item.fields.get("doi", ""))
            if key:
                works[key].update((s.student_number, s) for s in item.students)
    for item in items:
        if (
            item.kind != "acceptance"
            or item.action != "review"
            or item.problem
            or item.weak_identity
            or any(
                item.fields.get(field)
                for field in ("name", "student_number", "authors")
            )
        ):
            continue
        matched = works.get(doi(item.fields.get("doi", "")))
        if matched:
            item.students = list(matched.values())
            item.action = "create"
            item.reason = ""


def match(ctx: Context, items: list[Proposal]) -> None:
    active = _active(items)
    people = _roster(ctx, active)
    by_name: dict[str, list[Owner]] = defaultdict(list)
    for number in sorted(people):
        student = people[number]
        by_name[student.name].append(student)
    for item in active:
        item.students = []
        item.candidates = []
        item.revision = ""
        item.reason = ""
        item.action = "review"
        _identify(item, people, by_name)
    _match_letters(items)
