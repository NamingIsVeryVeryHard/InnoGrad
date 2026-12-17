"""Minimize outbound data and verify generated content before display."""

import re
import unicodedata
from typing import get_args
from dataclasses import dataclass

from .contract import (
    METRIC_CATALOG, PUBLICATION_LABELS, REVIEW_LABELS, SUBJECT_FIELDS, QuerySpec, PlannerInvalidOutputError,
    ResourceNotFoundError, ResultEnvelope,
    RetryableToolInputError, ScholarshipQuerySpec, StudentDegree, StudentIdFilter, TeacherAgentError, VisualArtifact, validate_query_spec,
)


SELECTED_STUDENT = "selected-student"
TEXT_FIELDS = {"major", "direction", "stage", "journal", "title", "award_name", "award_level",
               "keyword", "period", "task_id", "registration_number", "organizer"}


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


def has_free_text(spec):
    if isinstance(spec, ScholarshipQuerySpec) and any(
        getattr(spec.application_filters, field) is not None
        for field in spec.application_filters.model_fields_set & (TEXT_FIELDS | {"grade"})
    ):
        return True
    return any(free_text_filter(item) for item in spec.filters)


def planner_view(spec):
    if spec is None:
        return None
    safe = with_subject(spec, [SELECTED_STUDENT]) if student_ids(spec) else spec
    raw = safe.model_dump(by_alias=True)
    if isinstance(safe, ScholarshipQuerySpec):
        raw["application_filters"] = safe.application_filters.model_dump(
            exclude_unset=True, exclude=TEXT_FIELDS | {"grade"},
        )
    raw["filters"] = [item.model_dump() for item in safe.filters if not free_text_filter(item)]
    return validate_query_spec(raw)


def prepare_agent_question(message: str, students) -> tuple[str | None, list[str]]:
    matches = [ids for _, ids in _roster_mentions(message, students)]
    explicit = set().union(*(ids for ids in matches if len(ids) == 1))
    selected = set().union(*(ids & explicit or ids for ids in matches))
    return message.strip() or None, sorted(selected)


def agent_clarification_subjects(message, students):
    matches = [ids for _, ids in _roster_mentions(message, students)]
    explicit = set().union(*(ids for ids in matches if len(ids) == 1))
    return sorted(set().union(*(ids for ids in matches if len(ids) > 1 and ids.isdisjoint(explicit))))


def safe_agent_clarification(text: str) -> str | None:
    line = text.strip()
    if not line or len(line) > 200 or len(line.splitlines()) != 1 or re.search(r"[。！？.!?]", line[:-1]):
        return None
    if line.endswith(("？", "?")) or line.startswith(("请明确", "请选择", "请提供", "请指定")):
        if not re.search(r"[<>\[\]{}@/\\]|https?:|\d{6,}", line):
            return line
    return None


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


def agent_tool_view(result: ResultEnvelope) -> dict:
    if result.status != "ok":
        raise TeacherAgentError("请明确查询范围或选择一位学生")
    detail = result.applied_query.operation != "aggregate"
    return {
        "query_run_id": result.query_run_id,
        "metrics": _metrics(result),
        "breakdown": [row.model_dump(include={"group_key", "record_count", "student_count"})
                      for row in result.summary.breakdown],
        "pagination": result.pagination.model_dump() if result.pagination else None,
        "items": [item.model_dump(mode="json", by_alias=True) for item in result.items] if detail else [],
        "portrait": result.portrait.model_dump(mode="json", by_alias=True) if detail and result.portrait else None,
    }


_REFERENCE = re.compile(r"\[([A-Za-z0-9_-]+)(?::([A-Za-z0-9_]+))?\]")
_YEAR_LABEL = re.compile(r"(?<![A-Za-z0-9_])([0-9]{4})[ \t]*年(?![ \t]*级)")
_RELATIVE_PERIOD = re.compile(r"(?:上|下|这|那)一个(?:年度|学年|学期|季度|月份|月度|周期|月)")
_CN_NUMBER = r"[〇零一二两兩三四五六七八九十百千万萬亿億壹贰叁肆伍陆柒捌玖拾佰仟半]+"
_QUANTITY = re.compile(
    rf"{_CN_NUMBER}\s*(?:篇|人|项|条|名|位|次|倍|份|个|成|分之|%)|"
    rf"(?:共计?|总计|达到|为|是|有|占|增加|减少|超过|不足|等于)\s*{_CN_NUMBER}(?=\s|[，,。.;；、!！?？]|$)|"
    r"[%‰]|翻番|无人|无(?:任何|学生|论文|记录)|没有(?:任何)?(?:学生|人|论文|记录)|"
    r"(?ai:\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"[a-z]+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?)"
    r"\s+(?:papers?|records?|students?|percent)\b)"
)
_UNBOUND_REFERENCE = re.compile(r"[\[\]【】]|(?ai:\b(?:run[-_][a-z0-9_-]+|[a-z]+(?:_[a-z]+)+)\b)")
_INVALID_ANALYSIS = "分析包含未经查询结果验证的引用或数值"
_STATUS_DATE = re.compile(r"(?<![A-Za-z0-9_])status_date(?![A-Za-z0-9_])")
_BOUND_COUNT = re.compile(
    r"(?<![A-Za-z0-9_.+−－-])(?P<count>[0-9]+)[ \t]*(?P<unit>条|篇|人|名|份|项)[ \t]*"
    r"(?=\[(?P<run>[A-Za-z0-9_-]+):(?P<metric>[A-Za-z0-9_]+)\])"
)
_SENTENCE_END = re.compile(
    r"(?:[。！？；;]+|[.!?]+(?=\s|$))[”’」』]?(?:[ \t]*\[[A-Za-z0-9_-]+\](?=[ \t]*(?:\n|$)))*\s*|\n+|\Z"
)


_GROUP_VALUES = {
    "degree": {degree: degree for degree in get_args(StudentDegree)},
    "publication_status": PUBLICATION_LABELS,
    "review_status": REVIEW_LABELS,
}


def _claims_group_total(text, result, metrics):
    spec = result.applied_query
    dimensions = [spec.application_group] if isinstance(spec, ScholarshipQuerySpec) else getattr(spec, "group_by", [])
    rows = result.summary.breakdown
    for field in filter(None, dimensions):
        if field in _GROUP_VALUES:
            labels = _GROUP_VALUES[field]
            present = {labels.get(row.group_key.get(field)) for row in rows}
            mentioned = {label for label in labels.values() if label in text}
            if not mentioned:
                continue
            if len(mentioned) == 1 and all(
                card.drilldown_patch and any(
                    predicate.field == field and predicate.operator == "eq" and labels.get(predicate.value) in mentioned
                    for predicate in card.drilldown_patch.set_filters
                )
                for card in result.summary.metrics if card.key in metrics
            ):
                continue
            if len(mentioned) > 1 and mentioned == present:
                joined = "|".join(map(re.escape, mentioned))
                combined = re.search(rf"(?:{joined})(?:[、与和及](?:{joined}))+", text)
                if combined and all(label in combined[0] and text.count(label) == 1 for label in mentioned):
                    continue
            return True
        key = "task_id" if field == "task" else field
        labels = {row.label if field == "task" else row.group_key.get(key) for row in rows}
        prefix = text.split(f"[{result.query_run_id}:", 1)[0]
        if any(label and label in prefix for label in labels):
            return True
    return False


def render_agent_analysis(text: str, results: list[ResultEnvelope]) -> str:
    """Resolve quantitative references locally. Qualitative interpretations remain model-authored."""
    if not isinstance(text, str) or not text.strip():
        raise PlannerInvalidOutputError(_INVALID_ANALYSIS)
    runs = {result.query_run_id: _metrics(result) for result in results if result.status == "ok"}
    text = text.strip()
    cited = {match[1] for match in _REFERENCE.finditer(text)}
    if not cited or not cited <= runs.keys():
        raise PlannerInvalidOutputError(_INVALID_ANALYSIS)
    references = _REFERENCE.findall(text)
    for result in results:
        metrics = {metric for run, metric in references if run == result.query_run_id and metric}
        if metrics and _claims_group_total(text, result, metrics):
            raise PlannerInvalidOutputError(_INVALID_ANALYSIS)
    bound = set()
    for match in _BOUND_COUNT.finditer(text):
        metric = match["metric"]
        value = runs[match["run"]].get(metric)
        if (value is None or match["count"] != str(value)
                or text[:match.start()].rstrip().endswith(("-", "+", "−", "－"))):
            raise PlannerInvalidOutputError(_INVALID_ANALYSIS)
        unit = {"篇": "条", "名": "人"}.get(match["unit"], match["unit"])
        if METRIC_CATALOG[metric].unit != unit:
            raise PlannerInvalidOutputError(_INVALID_ANALYSIS)
        bound.add(match.end())
    names, periods = set(), []
    for result in results:
        if result.query_run_id in cited:
            if result.applied_query.time_range:
                period = result.applied_query.time_range
                periods.append((int(period.date_from[:4]), int(period.date_to[:4])))
            if result.applied_query.operation != "aggregate":
                names.update(item.student_name for item in result.items)
                if result.portrait:
                    names.add(result.portrait.student_name)
    prose = _REFERENCE.sub(" ", _BOUND_COUNT.sub(" ", text))
    if all(result.applied_query.time_range and result.applied_query.time_range.field == "status_date"
           for result in results if result.query_run_id in cited):
        prose = _STATUS_DATE.sub(" ", prose)
    for name in sorted(filter(None, names), key=len, reverse=True):
        if any(char.isalpha() and not char.isnumeric() for char in name):
            prose = prose.replace(name, " ")
    prose = unicodedata.normalize("NFKC", prose)
    prose = _RELATIVE_PERIOD.sub(" ", prose)
    prose = _YEAR_LABEL.sub(
        lambda match: " " if any(start <= int(match[1]) <= end for start, end in periods) else match[0], prose)
    if (_UNBOUND_REFERENCE.search(prose) or _QUANTITY.search(prose)
            or any(char.isdigit() or unicodedata.category(char) == "Cf" for char in prose)):
        raise PlannerInvalidOutputError(_INVALID_ANALYSIS)

    def replace(match):
        run, metric = match.groups()
        if run in runs:
            if metric is None or match.start() in bound:
                return f"[{run}]"
            if metric in runs[run]:
                return f"{runs[run][metric]} [{run}]"
        raise PlannerInvalidOutputError(_INVALID_ANALYSIS)

    return _REFERENCE.sub(replace, text)


def render_agent_response(text: str, results: list[ResultEnvelope]) -> tuple[str | None, str | None]:
    """Keep verified sentences independent of other cards in the turn."""
    kept = []
    omitted = False
    start = 0
    text = text.strip() if isinstance(text, str) else ""
    for end in _SENTENCE_END.finditer(text):
        segment = text[start:end.end()]
        start = end.end()
        sentence = segment.strip()
        if not sentence:
            if kept:
                kept.append(segment)
            continue
        try:
            if not any(char.isalpha() for char in _REFERENCE.sub("", sentence)) and not any(
                    match[2] for match in _REFERENCE.finditer(sentence)):
                raise PlannerInvalidOutputError(_INVALID_ANALYSIS)
            rendered = render_agent_analysis(sentence, results)
        except PlannerInvalidOutputError:
            omitted = True
            continue
        kept.append(segment.replace(sentence, rendered, 1))
    analysis = "".join(kept).strip()
    if not analysis:
        return None, "本次分析未能核实，请以结果卡为准。"
    return analysis, "部分分析未能核实，请以结果卡为准。" if omitted else None


MAX_VISUAL_HTML_BYTES = 16_384
MAX_VISUAL_TITLE_CHARS = 80

_VISUAL_BLOCK = re.compile(
    r"^[ \t]*```visual-(?P<kind>spec|html)\b(?P<extra>[^\n]*)"
    r"(?:\n(?P<body>.*?)(?:(?P<closed>^[ \t]*```[ \t]*\r?$)|\Z)|\Z)",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)
_TITLE_ATTR = re.compile(r"""title\s*=\s*(?:"([^"\n]{1,120})"|'([^'\n]{1,120})')""")
_DATA_BINDING = re.compile(r"\bwindow\s*\.\s*__INNOGRAD_DATA__\b")

_FORBIDDEN_PATTERNS = (
    ("external_url", re.compile(r"(?:https?|wss?|ftp)://", re.IGNORECASE)),
    ("protocol_relative_attr", re.compile(r"""(?:src|href|action)\s*=\s*["']\s*//""", re.IGNORECASE)),
    ("css_import", re.compile(r"@import\b", re.IGNORECASE)),
    ("script_src", re.compile(r"<script\b[^>]*\bsrc\s*=", re.IGNORECASE)),
    ("meta_tag", re.compile(r"<meta\b", re.IGNORECASE)),
    ("base_tag", re.compile(r"<base\b", re.IGNORECASE)),
    ("nested_embed", re.compile(r"<(?:iframe|object|embed|form)\b", re.IGNORECASE)),
    ("storage_or_cookie", re.compile(r"\b(?:document\.cookie|localStorage|sessionStorage|indexedDB)\b")),
    ("network_api", re.compile(r"\b(?:fetch\s*\(|(?:XMLHttpRequest|WebSocket|EventSource|sendBeacon)\b)")),
    ("frame_escape", re.compile(r"\b(?:window\.(?:top|parent|opener|open)|top\.location|parent\.postMessage)\b")),
)


@dataclass(frozen=True, slots=True)
class ExtractedTurnOutput:
    prose: str
    visual: VisualArtifact | None
    dropped_reason: str | None = None


def _parse_title(meta: str) -> str:
    match = _TITLE_ATTR.search(meta)
    if not match:
        return ""
    return (match[1] or match[2]).strip()[:MAX_VISUAL_TITLE_CHARS]


def extract_visual_artifact(raw_text: str, results: list[ResultEnvelope]) -> ExtractedTurnOutput:
    matches = list(_VISUAL_BLOCK.finditer(raw_text))
    if not matches:
        return ExtractedTurnOutput(raw_text.strip(), None)

    prose = _VISUAL_BLOCK.sub("\n", raw_text).strip()
    if len(matches) > 1:
        return ExtractedTurnOutput(prose, None, "multiple_visual_blocks")

    match = matches[0]
    if match["kind"].lower() != "html" or not match["closed"]:
        return ExtractedTurnOutput(prose, None, "invalid_visual_fence")

    run_ids = [result.query_run_id for result in results if result.status == "ok" and result.query_run_id]
    if not run_ids:
        return ExtractedTurnOutput(prose, None, "no_verified_results")

    html = match["body"].strip()
    if not html:
        return ExtractedTurnOutput(prose, None, "empty_html")
    if len(html.encode("utf-8")) > MAX_VISUAL_HTML_BYTES:
        return ExtractedTurnOutput(prose, None, "html_too_large")
    if not _DATA_BINDING.search(html):
        return ExtractedTurnOutput(prose, None, "missing_data_binding")
    for name, pattern in _FORBIDDEN_PATTERNS:
        if pattern.search(html):
            return ExtractedTurnOutput(prose, None, f"forbidden_pattern:{name}")

    return ExtractedTurnOutput(prose, VisualArtifact(
        title=_parse_title(match["extra"]),
        html=html,
        source_run_ids=run_ids,
    ))
