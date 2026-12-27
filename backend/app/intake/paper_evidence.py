"""Paper field values grounded in the existing attachment parser's page blocks."""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from ..materials.parsing import AttachmentText
from ..submissions.attachment_analysis import attachment_candidates
from ..submissions.forms import AUTHOR_IDENTITIES, DOI_RE
from ..submissions.paper_identity import paper_doi
from .contracts import Material

Value = str | int | list[str]
SourceMethod = Literal["rule", "external_agent", "student", "derived"]


class Evidence(BaseModel):
    field: str
    value: Value
    quote: str
    method: SourceMethod = "rule"
    file_id: str | None = None
    attachment_id: str | None = None
    page_number: int | None = None
    paragraph_id: str | None = None
    actor_id: str | None = None


class Source(BaseModel):
    file_id: str
    name: str
    media_type: str
    storage_key: str
    sha256: str
    size: int
    role: str
    evidence: list[Evidence] = Field(default_factory=list)
    blocks: list[AttachmentText]


class _Author(BaseModel):
    name: str
    order: int | None = None


STATUSES = {"submitted": 0, "accepted": 1, "published": 2}
STATUS_DATE = {
    "submitted": "submission_date",
    "accepted": "acceptance_date",
    "published": "publication_date",
}
FIELDS = frozenset(
    {
        "title",
        "doi",
        "article_url",
        "authors",
        "author_order",
        "author_identity",
        "journal",
        "contribution",
        "publication_status",
        *STATUS_DATE.values(),
    }
)
_LABELS: dict[str, str] = {
    "title": r"论文题名|论文题目|论文标题|论文名称|文章题名|题名|题目|标题|title|article title",
    "journal": r"期刊名称|期刊|刊物名称|刊名|会议名称|journal|venue",
    "doi": r"doi|digital object identifier",
    "article_url": r"文章链接|论文链接|article (?:url|link)|url",
    "authors": r"作者顺序|作者列表|论文作者|作者|authors?(?: list)?|byline",
    "submission_date": r"投稿日期|投稿时间|submitted(?: on)?|submission date|received(?: on)?|date received",
    "acceptance_date": r"录用日期|录用时间|接受日期|accepted(?: on)?|acceptance date|date accepted",
    "publication_date": r"(?:正式)?(?:发表|出版|刊发)(?:日期|时间)|published(?: online)?(?: on)?|publication date|date published",
    "contribution": r"贡献记录|本人贡献|作者贡献|贡献声明|(?:author )?contribution(?:s)?",
}
_LABEL = re.compile(
    r"^(?:"
    + "|".join(f"(?P<{field}>{label})" for field, label in _LABELS.items())
    + r")(?:(?:[ \t]*[:：][ \t]*|[ \t]+)(?P<value>.*))?$",
    re.IGNORECASE,
)
_NAMES = re.compile(r"[\r\n、,，;；]+")
_NUMBERED = re.compile(r"(\d{1,3})[.、．)]\s*(.+)")
_REFERENCE = re.compile(
    r"^\s*#*\s*(?:\d+\.?\s*)?(?:references\b|bibliography\b|参考文献)", re.IGNORECASE
)
_DOI_LINK = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)
_AUTHORS = TypeAdapter(list[_Author])
_DATE = re.compile(r"(\d{4})[-/.年]\s*(\d{1,2})[-/.月]\s*(\d{1,2})(?:日)?")
_MISSING = re.compile(
    r"^(?:无|未知|待补|暂无|待定|未定|none|tbd|n/a|-+)$", re.IGNORECASE
)


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def string(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def doi(value: object) -> str:
    raw = paper_doi({"doi": value})
    return raw if len(raw) <= 300 else ""


def link(value: object) -> str:
    raw = string(value)
    if len(raw) > 2000 or re.search(r"\s", raw):
        return ""
    try:
        url = urlsplit(raw)
        if (
            url.scheme.lower() in {"http", "https"}
            and url.hostname
            and not url.username
        ):
            return raw
    except ValueError:
        pass
    return ""


def names(raw: str) -> list[str]:
    authors = [part.strip() for part in _NAMES.split(raw) if part.strip()]
    numbers = [_NUMBERED.fullmatch(author) for author in authors]
    if any(numbers):
        if len(numbers) != sum(
            match is not None and int(match[1]) == index
            for index, match in enumerate(numbers, 1)
        ):
            return []
        authors = [match[2].strip() for match in numbers if match]
    return (
        authors
        if len(authors) <= 100 and all(len(name) <= 200 for name in authors)
        else []
    )


def clean(field: str, raw: str) -> Value | None:
    value = raw.strip()
    if not value or _MISSING.fullmatch(value):
        return None
    if field == "doi":
        return doi(value) or None
    if field == "article_url":
        return link(value) or None
    if field == "authors":
        return names(value) or None
    if field == "author_order":
        return (
            int(value) if re.fullmatch(r"[1-9]\d?", value) or value == "100" else None
        )
    if field == "author_identity":
        return value if value in AUTHOR_IDENTITIES else None
    if field == "publication_status":
        return value if value in STATUSES else None
    if field in STATUS_DATE.values():
        date_match = _DATE.fullmatch(value)
        if date_match:
            try:
                return date(*(int(part) for part in date_match.groups())).isoformat()
            except ValueError:
                pass
        return None
    bound = 500 if field == "title" else 1500
    return value if len(value) <= bound else None


def comparable(value: object) -> object:
    return normalized(value) if isinstance(value, str) else value


def names_from_form(form: Mapping[str, object]) -> list[str]:
    authors = form.get("authors")
    if isinstance(authors, str):
        return names(authors)
    try:
        entries = _AUTHORS.validate_python(authors)
    except ValidationError:
        return []
    if all(entry.order is not None for entry in entries):
        entries.sort(key=lambda entry: entry.order or 0)
    return [entry.name.strip() for entry in entries]


def literal_quote(quote: str, text: str) -> bool:
    # Match verbatim characters, allowing only the PDF's line wrapping to differ.
    return bool(quote.strip()) and " ".join(quote.split()) in " ".join(text.split())


def _lines(block: AttachmentText) -> list[str]:
    lines: list[str] = []
    for raw in block.text.splitlines():
        line = raw.strip()
        if _REFERENCE.match(line):
            break
        if line:
            lines.append(line)
    return lines


def front_blocks(blocks: Iterable[AttachmentText]) -> list[AttachmentText]:
    front: list[AttachmentText] = []
    for block in blocks:
        if block.page_number in (None, 1) and (
            block.ocr_confidence is None or block.ocr_confidence >= 0.85
        ):
            front.append(block)
        if len(front) >= 40 or any(
            _REFERENCE.match(line) for line in block.text.splitlines()
        ):
            break
    return front


def _label(line: str) -> tuple[str, str] | None:
    matched = _LABEL.fullmatch(line)
    if matched:
        for field in _LABELS:
            if matched[field] is not None:
                return field, string(matched["value"])
    return None


def _contribution(value: str, student: str) -> str:
    # A named declaration for a coauthor must not become the student's statement.
    match = re.match(
        r"^(.{1,100}?)(?:\s*负责|\s+(?:was responsible for|contributed)\b)",
        value,
        re.IGNORECASE,
    )
    if match is None or normalized(match[1]) != normalized(student):
        return ""
    return value[len(match[1]) :].strip()


def _rule_fields(block: AttachmentText, student: str) -> list[tuple[str, Value, str]]:
    lines = _lines(block)
    found: list[tuple[str, Value, str]] = []
    for index, line in enumerate(lines):
        labeled = _label(line)
        if not labeled:
            if (
                (index == 0 or _label(lines[index - 1]) != ("doi", ""))
                and (_DOI_LINK.match(line) or DOI_RE.fullmatch(line))
                and (value := doi(line))
            ):
                found.append(("doi", value, line))
                if _DOI_LINK.match(line):
                    found.append(("article_url", line, line))
            continue
        field, raw = labeled
        quote = line
        if not raw and index + 1 < len(lines) and not _label(lines[index + 1]):
            raw = lines[index + 1]
            quote += "\n" + raw
        if field == "authors" and _NUMBERED.fullmatch(raw):
            start = index + 1 if quote == line else index + 2
            for author in lines[start:]:
                if not _NUMBERED.fullmatch(author):
                    break
                raw += "\n" + author
                quote += "\n" + author
        if field == "contribution" and not line.startswith("本人贡献"):
            raw = _contribution(raw, student)
        if not (value := clean(field, raw)):
            continue
        found.append((field, value, quote))
        if field in STATUS_DATE.values():
            # A labeled actual event date supports the corresponding stage.
            # Negated, planned and estimated events do not match these labels.
            state = next(state for state, key in STATUS_DATE.items() if key == field)
            if isinstance(value, str) and value <= date.today().isoformat():
                found.append(("publication_status", state, quote))
    return found


def _role(evidence: list[Evidence]) -> str:
    fields = {item.field for item in evidence}
    for field, role in (
        ("contribution", "contribution_proof"),
        ("publication_date", "publication_proof"),
        ("acceptance_date", "acceptance_proof"),
        ("submission_date", "submission_proof"),
        ("article_url", "article_page"),
        ("authors", "author_order_proof"),
        ("title", "paper_fulltext"),
    ):
        if field in fields:
            return role
    return "other_proof"


def extract(material: Material, student: str) -> Source:
    front = front_blocks(material.blocks)
    evidence: list[Evidence] = []
    for block in front:
        for field, value, quote in _rule_fields(block, student):
            if literal_quote(quote, block.text):
                evidence.append(
                    Evidence(
                        field=field,
                        value=value,
                        quote=quote,
                        file_id=material.file_id,
                        page_number=block.page_number,
                        paragraph_id=block.paragraph_id,
                    )
                )
    for candidate in attachment_candidates("paper", front, student, False):
        field = string(candidate.get("field"))
        raw = string(candidate.get("value"))
        quote = string(candidate.get("quote"))
        if candidate.get("auto_fill") is not True or field not in {
            "title",
            "journal",
            "doi",
            "authors",
        }:
            continue
        value = clean(field, raw)
        if value is None:
            continue
        for block in front:
            if (
                block.page_number == candidate.get("page_number")
                and block.paragraph_id == candidate.get("paragraph_id")
                and literal_quote(quote, "\n".join(_lines(block)))
            ):
                item = Evidence(
                    field=field,
                    value=value,
                    quote=quote,
                    file_id=material.file_id,
                    page_number=block.page_number,
                    paragraph_id=block.paragraph_id,
                )
                if item not in evidence:
                    evidence.append(item)
                break
    return Source(
        file_id=material.file_id,
        name=material.name,
        media_type=material.media_type,
        storage_key=material.storage_key,
        sha256=material.sha256,
        size=material.size,
        role=_role(evidence),
        evidence=evidence,
        blocks=material.blocks,
    )


def external_value(
    field: str, raw: str, quote: str, student: str, block: AttachmentText
) -> Value | None:
    """Authorize a value only when the selected original text supports the field."""
    value = clean(field, raw)
    original = "\n".join(_lines(block))
    if value is None or not literal_quote(quote, original):
        return None
    observed = _rule_fields(block, student)
    if any(
        name == field
        and comparable(candidate) == comparable(value)
        and (
            literal_quote(source, quote)
            or (literal_quote(quote, source) and clean(field, quote) == value)
        )
        for name, candidate, source in observed
    ):
        return value
    if _label(quote) or quote not in _lines(block):
        return None
    if field == "contribution" and _contribution(quote, student) == value:
        return value
    if (
        field in {"doi", "article_url", "title", "journal"}
        and isinstance(value, str)
        and normalized(quote) == normalized(value)
    ):
        return value
    if field == "authors" and isinstance(value, list) and names(quote) == value:
        return value
    return None
