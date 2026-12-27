"""One proposed document for each data row in a decoded CSV or XLSX original."""

import csv
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from io import StringIO

from ..materials.parsing import AttachmentText
from .contracts import Material
from .portfolio_extract_labels import (
    EXCLUSIVE,
    KIND_HEADERS,
    KIND_NAMES,
    PROFILE,
    clean_value,
    field_for,
    kind_value,
    label_key,
)
from .portfolio_types import Citation, Document, Kind

_HEADER_ROWS = 12
_CAPTIONS: tuple[tuple[Kind, str], ...] = (
    ("acceptance", r"录用"),
    ("transcript", r"成绩(?:单|表|汇总)?|transcript"),
    ("award", r"获奖|奖励|荣誉|awards?"),
    ("practice", r"实习|实践|internships?"),
    ("proposal", r"开题"),
    ("progress", r"中期|进展"),
    ("paper", r"论文(?:发表|成果|清单|列表|汇总|信息)|^论文$|^papers?$|publications"),
    ("roster", r"学生(?:名单|信息|档案)|^名单$|学籍|roster"),
)
_TOTAL = re.compile(r"(?:合计|总计|小计|平均分?|total|average)[:：]?", re.IGNORECASE)
_REQUIRED: dict[Kind, tuple[str, ...]] = {
    "paper": ("title",),
    "acceptance": ("title",),
    "proposal": ("title",),
    "award": ("title",),
    "transcript": ("course", "grade"),
    "roster": ("student_number", "name"),
}
_REQUIRED_NAMES = {
    "title": "题目或名称",
    "course": "课程",
    "grade": "成绩",
    "student_number": "学号",
    "name": "姓名",
}


@dataclass(frozen=True)
class _Row:
    cells: list[str]
    block: AttachmentText
    sheet: str | None
    number: int | None


def finish(
    kind: Kind,
    fields: dict[str, str],
    evidence: list[Citation],
    problems: list[str],
    weak_identity: bool = False,
    fallback: str = "",
) -> Document:
    numbers = fields.get("student_number", "").split("、")
    people = fields.get("name", "").split("、")
    if len(numbers) > 1 or len(people) > 1:
        if kind not in ("paper", "acceptance", "award", "practice"):
            problems.append("材料包含多名学生，请按学生拆分或确认归属")
        elif all((numbers[0], people[0])) and len(numbers) != len(people):
            problems.append("学号与姓名数量不一致，请确认学生归属")
    if (
        kind in ("paper", "acceptance")
        and "publication_status" not in fields
        and not any("核对状态" in problem for problem in problems)
    ):
        today = date.today().isoformat()
        for field, status in (
            ("publication_date", "published"),
            ("acceptance_date", "accepted"),
        ):
            value = fields.get(field, "")
            if value and value <= today[: len(value)]:
                fields["publication_status"] = status
                evidence.extend(
                    item.model_copy(update={"field": "publication_status"})
                    for item in evidence[:]
                    if item.field == field
                )
                break
    missing = [
        _REQUIRED_NAMES[field]
        for field in _REQUIRED.get(kind, ())
        if not fields.get(field)
    ]
    if missing:
        problems.append(f"原文未明确标出{'、'.join(missing)}，请补充")
    if kind == "practice" and not {"organization", "content", "title"} & fields.keys():
        problems.append("原文未明确标出实践单位或内容，请补充")
    label = KIND_NAMES[kind]
    owner = fields.get("name", "")
    title = fields.get("title") or fields.get("course")
    if not title and kind == "practice" and "organization" in fields:
        title = f"{fields['organization']}实践"
    if not title:
        title = f"{owner}的{label}" if owner else fallback or label
    return Document(
        kind=kind,
        title=title,
        fields=fields,
        evidence=evidence,
        weak_identity=weak_identity,
        problem="；".join(dict.fromkeys(problems)) or None,
    )


def _rows(material: Material) -> Iterator[_Row]:
    for block in material.blocks:
        cells = next(
            csv.reader(StringIO(block.text, newline=""), strict=True), list[str]()
        )
        place = block.paragraph_id or ""
        sheet, _, number = place.rpartition("!")
        number = number.removeprefix("row:")
        yield _Row(
            cells, block, sheet or None, int(number) if number.isdecimal() else None
        )


def _headers(cells: list[str]) -> int:
    known = 0
    for cell in cells:
        key = label_key(cell)
        if (
            key in KIND_HEADERS
            or key in EXCLUSIVE
            or any(
                field_for(kind, cell)
                for kind in ("roster", "paper", "award", "practice")
            )
        ):
            known += 1
    return known


def _is_header(cells: list[str], first: bool) -> bool:
    filled = [cell for cell in cells if cell.strip()]
    known = _headers(filled)
    return known >= 2 and (first or known * 2 > len(filled))


def _caption_kind(captions: list[str]) -> Kind | None:
    matched: set[Kind] = {
        kind
        for text in captions
        for kind, pattern in _CAPTIONS
        if re.search(pattern, text, re.IGNORECASE)
    }
    return next(iter(matched)) if len(matched) == 1 else None


def _citation(row: _Row, field: str, value: str) -> Citation:
    quote = value.strip()
    if quote not in row.block.text:
        quote = quote.replace('"', '""')
    return Citation(
        field=field,
        quote=quote[:500],
        page_number=row.block.page_number,
        paragraph_id=row.block.paragraph_id,
        row=row.number,
        sheet=row.sheet,
    )


def _row_kind(
    headers: list[str], row: _Row, caption: Kind | None
) -> tuple[Kind, str | None]:
    explicit: set[Kind] = set()
    for header, cell in zip(headers, row.cells, strict=False):
        key = label_key(header)
        if key in KIND_HEADERS and cell.strip():
            kind = kind_value(cell)
            if kind:
                explicit.add(kind)
            elif key not in ("类型", "类别", "type", "category"):
                explicit.add("unknown")
    if len(explicit) == 1:
        kind = next(iter(explicit))
        return kind, "暂不支持此材料类型，请核对" if kind == "unknown" else None
    if explicit:
        return "unknown", "该行标注了多个材料类型，请核对"
    kinds: set[Kind] = {
        EXCLUSIVE[label_key(header)]
        for header in headers
        if label_key(header) in EXCLUSIVE
    }
    if len(kinds) > 1:
        kinds = {
            EXCLUSIVE[label_key(header)]
            for header, cell in zip(headers, row.cells, strict=False)
            if label_key(header) in EXCLUSIVE and cell.strip()
        }
        if len(kinds) > 1:
            return "unknown", "该行包含多类材料，请拆分后核对"
    if kinds == {"paper"} and caption == "acceptance":
        return "acceptance", None
    if kinds:
        return next(iter(kinds)), None
    mapped = {field_for("roster", header) for header in headers}
    if caption and caption != "roster":
        return caption, None
    unfamiliar = [header for header in headers if field_for("roster", header) is None]
    unfamiliar = [header for header in unfamiliar if header.strip()]
    other = any(
        field_for(kind, header)
        for header in unfamiliar
        for kind in ("paper", "award", "practice")
    )
    if {"student_number", "name"} <= mapped and (
        caption == "roster" or (not other and (mapped & PROFILE or not unfamiliar))
    ):
        return "roster", None
    return "unknown", "表头不足以确定材料类型，请核对"


def _document(headers: list[str], row: _Row, caption: Kind | None) -> Document:
    kind, problem = _row_kind(headers, row, caption)
    problems = [problem] if problem else []
    fields: dict[str, str] = {}
    evidence: list[Citation] = []
    conflicts: set[str] = set()
    if len(row.cells) > len(headers) and any(
        cell.strip() for cell in row.cells[len(headers) :]
    ):
        problems.append("数据列数与表头不符，请核对该行")
    for header, cell in zip(headers, row.cells, strict=False):
        field = field_for(kind, header)
        if not field or not cell.strip():
            continue
        value, invalid = clean_value(field, cell)
        if invalid:
            problems.append(f"{header.strip()}：{invalid}")
        if value is None and not invalid:
            continue
        evidence.append(_citation(row, field, cell))
        if value is None or field in conflicts:
            continue
        if field in fields and fields[field] != value:
            conflicts.add(field)
            del fields[field]
            problems.append(f"{header.strip()}：同一字段有多个不同值，请核对")
            continue
        fields[field] = value
    if kind == "unknown" and evidence:
        evidence.append(
            _citation(row, "document", row.block.text).model_copy(
                update={"quote": row.block.text[:500]}
            )
        )
    if not evidence:
        first = next((cell for cell in row.cells if cell.strip()), "")
        evidence.append(_citation(row, "document", first))
        problems.append("该行没有可识别的字段，请核对")
    place = f"{row.sheet or '表格'}第 {row.number} 行" if row.number else "表格行"
    return finish(
        kind, fields, evidence, problems, fallback=f"{place}{KIND_NAMES[kind]}"
    )


def _sheet(rows: list[_Row]) -> list[Document]:
    result: list[Document] = []
    captions = [rows[0].sheet] if rows[0].sheet else []
    caption = _caption_kind(captions)
    headers: list[str] = []
    for index, row in enumerate(rows):
        if row.cells == headers:
            continue
        if _is_header(row.cells, not headers):
            headers = row.cells
            nearest = _caption_kind(captions[1:] if rows[0].sheet else captions)
            caption = nearest or caption
            continue
        filled = [cell.strip() for cell in row.cells if cell.strip()]
        if headers and filled and _TOTAL.fullmatch(filled[0]):
            continue
        if headers:
            result.append(_document(headers, row, caption))
            continue
        captions.append(" ".join(cell for cell in row.cells if cell.strip()))
        if index + 1 >= _HEADER_ROWS:
            break
    if headers:
        return result
    first = rows[0]
    text = next((cell for cell in first.cells if cell.strip()), first.block.text)
    name = f"工作表 {first.sheet}" if first.sheet else "未识别表格"
    return [
        finish(
            "unknown",
            {},
            [_citation(first, "document", text)],
            ["未找到可识别的表头，请核对表格"],
            fallback=name,
        )
    ]


def extract_table(material: Material) -> list[Document]:
    sheets: dict[str | None, list[_Row]] = {}
    for row in _rows(material):
        sheets.setdefault(row.sheet, []).append(row)
    return [document for rows in sheets.values() for document in _sheet(rows)]
