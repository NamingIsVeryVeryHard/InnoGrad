import re
import unicodedata
from hashlib import sha256

from .paper_evidence import doi, normalized
from .portfolio_types import Kind, Proposal

PAPER_KINDS: tuple[Kind, ...] = ("paper", "acceptance")
PERSON_FIELDS = frozenset({"student_number", "name"})
IDENTITY_FIELDS = ("title", "doi")
_STATUS_RANK = {"accepted": 1, "published": 2}
_LABELS = {
    "title": "标题",
    "authors": "作者",
    "doi": "DOI",
    "journal": "期刊",
    "publication_status": "发表状态",
    "publication_date": "发表日期",
    "acceptance_date": "录用日期",
    "author_order": "署名顺序",
    "year": "年级",
    "degree": "学位",
    "major": "专业",
    "direction": "研究方向",
    "stage": "培养阶段",
    "level": "级别",
    "date": "日期",
    "issuer": "颁发单位",
    "certificate_number": "证书编号",
    "grade": "成绩",
    "credits": "学分",
    "course": "课程",
    "term": "学期",
    "organization": "单位",
    "period": "时间",
}


def label(field: str) -> str:
    return _LABELS.get(field, field)


def _compact(value: str) -> str:
    return "".join(normalized(value).split())


def _words(value: str) -> str:
    text = _compact(value)
    letters = "".join(char for char in text if unicodedata.category(char)[0] in "LN")
    return letters or text


def _authors(value: str) -> str:
    names = re.split(r"[、,，;；]", value)
    return "|".join(name for part in names if (name := _words(part)))


def comparable(field: str, value: str) -> str:
    """Ignore presentation differences, never differences in meaning."""
    if field == "doi":
        return doi(value) or _compact(value)
    if field == "authors":
        return _authors(value)
    if field in ("title", "journal"):
        return _words(value)
    if field.endswith("date") and (parts := re.findall(r"\d+", value)):
        return "-".join(str(int(part)) for part in parts)
    if field in ("grade", "credits") and re.fullmatch(r"\d+(\.\d+)?", value.strip()):
        return str(float(value))
    return _compact(value)


def covers(field: str, known: str, value: str) -> bool:
    if comparable(field, known) == comparable(field, value):
        return True
    return field == "publication_status" and (
        _STATUS_RANK.get(known, 0) >= _STATUS_RANK.get(value, 3)
    )


def compatible(field: str, first: str, second: str) -> bool:
    return covers(field, first, second) or covers(field, second, first)


def merge(known: dict[str, str], fields: dict[str, str]) -> None:
    for field, value in fields.items():
        if field not in known or (
            not covers(field, known[field], value)
            and compatible(field, known[field], value)
        ):
            known[field] = value


def work_fields(proposal: Proposal) -> dict[str, str]:
    """Another author's student identity must not enter a shared contribution."""
    fields = {
        field: value
        for field, value in proposal.fields.items()
        if value.strip() and field not in PERSON_FIELDS
    }
    fields.setdefault("title", proposal.title)
    return fields


def _personal(proposal: Proposal, fields: dict[str, str]) -> list[tuple[str, ...]]:
    title = _words(fields["title"])
    if proposal.kind in PAPER_KINDS:
        return [("title", title)]
    if proposal.kind == "transcript":
        course = _compact(fields.get("course") or fields["title"])
        return [("course", course, _compact(fields.get("term", "")))]
    if proposal.kind == "award":
        keys = [("award", title, comparable("date", fields.get("date", "")))]
        if number := _compact(fields.get("certificate_number", "")):
            keys.append(("certificate", number, _words(fields.get("issuer", ""))))
        return keys
    if proposal.kind == "practice":
        place = _words(fields.get("organization", ""))
        return [("practice", title, place, _compact(fields.get("period", "")))]
    content = [f"{key}={_compact(value)}" for key, value in sorted(fields.items())]
    row = next(
        (f"{item.sheet}:{item.row}" for item in proposal.evidence if item.row), ""
    )
    return [("content", *content), ("source", proposal.sha256, row, title)]


def aliases(proposal: Proposal, fields: dict[str, str]) -> set[str]:
    group = "paper" if proposal.kind in PAPER_KINDS else proposal.kind
    keys = {
        (group, owner.student_number, *key)
        for owner in proposal.students
        for key in _personal(proposal, fields)
    }
    if group == "paper":
        if identifier := doi(fields.get("doi")):
            keys.add(("doi", identifier))
        if authors := _authors(fields.get("authors", "")):
            keys.add(("title-authors", _words(fields["title"]), authors))
    return {sha256("\x1f".join(key).encode()).hexdigest() for key in keys}
