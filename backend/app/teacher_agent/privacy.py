"""Minimize outbound data and verify generated content before display."""

import re

from .contract import (
    METRIC_CATALOG, SUBJECT_FIELDS, QuerySpec, PlannerInvalidOutputError,
    ResourceNotFoundError, ResultEnvelope, RetryableToolInputError, ScholarshipQuerySpec,
    StudentIdFilter, TeacherAgentError, validate_query_spec,
)


SELECTED_STUDENT = "selected-student"
TEXT_FIELDS = {"major", "direction", "stage", "journal", "title", "award_name", "award_level",
               "keyword", "period", "task_id", "registration_number", "application_number", "organizer"}


def _roster_mentions(message, students):
    matches = {}
    for student in students:
        name = re.sub(r"[（(][^（）()]+[）)]$", "", student.name).strip()
        for identifier in (student.name, name, student.number, student.id):
            if identifier and identifier in message:
                matches.setdefault(identifier, set()).add(student.id)
    if matches:
        pattern = re.compile("|".join(map(re.escape, sorted(matches, key=len, reverse=True))))
        for match in pattern.finditer(message):
            yield match, matches[match[0]]


def prepare_question(message, students):
    parts, selected, cursor = [], set(), 0
    for match, ids in _roster_mentions(message, students):
        parts.extend((message[cursor:match.start()], "指定学生"))
        selected.update(ids)
        cursor = match.end()
    parts.append(message[cursor:])
    question = "".join(parts).strip()
    return question or None, sorted(selected)


def subject_filter(ids):
    if not ids:
        raise ResourceNotFoundError("记录不存在或无权访问")
    if len(ids) > 50:
        raise TeacherAgentError("命中的学生超过 50 人，请缩小筛选范围")
    return StudentIdFilter(operator="eq" if len(ids) == 1 else "in", value=ids[0] if len(ids) == 1 else sorted(ids))


def resolve_subjects(spec, students, *, retry_unknown_name=False):
    selectors = [item for item in spec.filters if item.field in SUBJECT_FIELDS]
    if not selectors:
        return spec
    visible_ids = {student.id for student in students}
    matched = visible_ids.copy()
    unknown_name = False
    for item in selectors:
        if item.field == "student_id":
            requested = set(item.value if isinstance(item.value, list) else [item.value])
            if not requested <= visible_ids:
                raise ResourceNotFoundError("记录不存在或无权访问")
            matched &= requested
        else:
            attr = "number" if item.field == "student_number" else "name"
            if item.operator == "contains":
                matches = {student.id for student in students if item.value.casefold() in getattr(student, attr).casefold()}
            else:
                matches = {student.id for student in students if getattr(student, attr) == item.value}
            if not matches and item.field == "student_number":
                raise ResourceNotFoundError("记录不存在或无权访问")
            unknown_name |= not matches and item.field == "student_name"
            matched &= matches
    if retry_unknown_name and unknown_name:
        raise RetryableToolInputError("student_name 未匹配当前可查询的学生，请核对姓名或请教师确认。")
    return with_subject(spec, sorted(matched))


def with_subject(spec, ids):
    raw = spec.model_dump(by_alias=True)
    raw["filters"] = [item for item in raw["filters"] if item["field"] not in SUBJECT_FIELDS]
    raw["filters"].append(subject_filter(ids).model_dump())
    return validate_query_spec(raw)


def student_ids(spec):
    if spec:
        for item in spec.filters:
            if item.field == "student_id":
                return item.value if isinstance(item.value, list) else [item.value]
    return []


def free_text_filter(item):
    if item.field == "year":
        return any(not re.fullmatch(r"(?:19|20)[0-9]{2}级", str(value))
                   for value in (item.value if isinstance(item.value, list) else [item.value]))
    return item.field in TEXT_FIELDS


def _private_application_fields(filters):
    excluded = set()
    for key in filters.model_fields_set & (TEXT_FIELDS | {"grade"}):
        value = getattr(filters, key)
        if value is None:
            continue
        if key == "period" and re.fullmatch(r"[0-9]{4}-[0-9]{4}", value):
            continue
        if key == "grade" and re.fullmatch(r"(?:19|20)[0-9]{2}级", value):
            continue
        excluded.add(key)
    return excluded


def has_free_text(spec):
    if isinstance(spec, ScholarshipQuerySpec) and _private_application_fields(spec.application_filters):
        return True
    return any(free_text_filter(item) for item in spec.filters)


def planner_view(spec: QuerySpec | None) -> QuerySpec | None:
    if spec is None:
        return None
    safe = with_subject(spec, [SELECTED_STUDENT]) if student_ids(spec) else spec
    raw = safe.model_dump(by_alias=True)
    if isinstance(safe, ScholarshipQuerySpec):
        raw["application_filters"] = safe.application_filters.model_dump(
            exclude_unset=True, exclude=_private_application_fields(safe.application_filters),
        )
    raw["filters"] = [item.model_dump() for item in safe.filters if not free_text_filter(item)]
    return validate_query_spec(raw)


def resolve_agent_spec(spec: QuerySpec, selected, visible_students) -> QuerySpec:
    requested = set(student_ids(spec))
    if SELECTED_STUDENT in requested:
        if not selected:
            raise PlannerInvalidOutputError("查询中的指定学生无效")
        requested.remove(SELECTED_STUDENT)
        requested.update(selected)
        raw = spec.model_dump(by_alias=True)
        raw["filters"] = [subject_filter(sorted(requested)).model_dump() if item["field"] == "student_id" else item
                          for item in raw["filters"]]
        spec = validate_query_spec(raw)
    return resolve_subjects(spec, visible_students, retry_unknown_name=True)


def _metrics(result: ResultEnvelope) -> dict[str, int]:
    return {card.key: card.value for card in result.summary.metrics
            if card.key in METRIC_CATALOG and card.group_key is None}


def applied_query_view(spec: QuerySpec) -> dict:
    safe = planner_view(spec)
    scope = safe.model_dump(mode="json", by_alias=True, include={
        "domain", "operation", "basis", "time_range", "distinct_subject", "group_by", "sort",
        "application_filters", "application_group",
    })
    visible = {item.field: item for item in safe.filters if item.field not in {"student_name", "student_number"}}
    scope["filters"] = []
    for item in spec.filters:
        predicate = visible[item.field].model_dump() if item.field in visible else item.model_dump(exclude={"value"})
        if item.field == "year":
            predicate["field"] = "grade"
        scope["filters"].append(predicate)
    if "group_by" in scope:
        scope["group_by"] = ["grade" if field == "year" else field for field in scope["group_by"]]
        if scope["sort"]["field"] == "year":
            scope["sort"]["field"] = "grade"
    if isinstance(spec, ScholarshipQuerySpec):
        scope["application_filter_fields"] = list(spec.application_filters.model_dump(exclude_unset=True))
    return scope


def agent_tool_view(result: ResultEnvelope) -> dict:
    if result.status != "ok":
        raise TeacherAgentError("请明确查询范围或选择一位学生")
    detail = result.applied_query.operation != "aggregate"
    return {
        "query_run_id": result.query_run_id,
        "applied_query": applied_query_view(result.applied_query),
        "metrics": _metrics(result),
        "breakdown": [row.model_dump(include={"group_key", "record_count", "student_count"})
                      for row in result.summary.breakdown],
        "pagination": result.pagination.model_dump() if result.pagination else None,
        "items": [item.model_dump(mode="json", by_alias=True) for item in result.items] if detail else [],
        "portrait": result.portrait.model_dump(mode="json", by_alias=True) if detail and result.portrait else None,
    }
