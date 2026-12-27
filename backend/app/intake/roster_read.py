"""Bounded roster decoding and field-level references into immutable originals."""

import csv
import re
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from typing import Literal
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import BaseModel, ConfigDict

from .contracts import Material

MAX_FILE_BYTES = 6 * 1024 * 1024
MAX_ROWS = 2500
MAX_COLUMNS = 64
MAX_QUOTE = 300
MAX_DOCUMENT_FIELDS = 64
RULE_VERSION = "student-records-v1"
READ_ERRORS = (
    csv.Error,
    BadZipFile,
    InvalidFileException,
    struct.error,
    zlib.error,
    SyntaxError,
    ValueError,
    LookupError,
    TypeError,
    OSError,
    EOFError,
    RuntimeError,
    OverflowError,
    AttributeError,
)

# Treat guidance and unit columns as evidence only. Neither is a profile field.
_ALIASES = {
    "student_number": (
        "学号",
        "学籍号",
        "学生学号",
        "学生编号",
        "学生号",
        "学籍编号",
        "student number",
        "student no",
        "student id",
        "number",
    ),
    "name": (
        "姓名",
        "学生姓名",
        "学生",
        "研究生姓名",
        "姓名（中文）",
        "name",
        "student name",
    ),
    "degree": ("学位", "学位层次", "学历层次", "培养层次", "研究生类型", "degree"),
    "year": ("年级", "入学年份", "入学年级", "入学年度", "year", "grade"),
    "major": ("专业", "专业名称", "所学专业", "学科专业", "major"),
    "direction": (
        "研究方向",
        "专业方向",
        "方向",
        "研究领域",
        "direction",
        "research direction",
    ),
    "stage": ("培养阶段", "阶段", "当前阶段", "stage"),
    "unit": ("培养单位", "院系", "学院"),
    "teacher": ("导师", "导师姓名", "指导老师", "指导教师", "指导教师姓名", "teacher"),
}


def _normalize(label: str) -> str:
    return re.sub(r"[\s_.＊*：:，-]+", "", label.casefold())


_HEADERS = {
    _normalize(label): key for key, aliases in _ALIASES.items() for label in aliases
}
_LABELS = sorted(
    (label for labels in _ALIASES.values() for label in labels), key=len, reverse=True
)
_LABEL_START = re.compile(
    r"(?<![^\s，,；;。|])(?P<label>"
    + "|".join(map(re.escape, _LABELS))
    + r")(?:[ \t]*[:：=][ \t]*|[ \t]+)",
    re.IGNORECASE,
)
_CERTIFICATE = re.compile(
    r"(?:兹证明|特此证明|证明人?[:：]|^)[ \t]*([\u3400-\u9fff·]{2,12}?)(?:同学|的证明|证明[。！]?$)",
    re.MULTILINE,
)
_IDENTITY_LINE = re.compile(
    r"^[ \t]*(?P<number>[A-Za-z]{0,8}\d[A-Za-z0-9_-]{1,30})[ \t,，]+(?P<name>[\u3400-\u9fff·]{2,12})[ \t]*$",
    re.MULTILINE,
)
_NAME_ONLY = re.compile(r"(?:证明\s*)?([\u3400-\u9fff·]{2,5})")


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    value: str
    quote: str
    file_id: str
    sha256: str
    method: str
    rule_version: str = RULE_VERSION
    sheet: str | None = None
    row: int | None = None
    cell: str | None = None
    header: str | None = None
    page_number: int | None = None
    paragraph_id: str | None = None
    parser: str | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class Piece:
    evidence: list[Evidence]
    problem: str | None = None

    @property
    def roster(self) -> bool:
        return self.evidence[0].method in ("csv", "xlsx")

    @property
    def number(self) -> str | None:
        numbers = {
            item.value for item in self.evidence if item.field == "student_number"
        }
        return next(iter(numbers)) if len(numbers) == 1 else None


class RosterProblem(ValueError):
    """Safe validation message for a single source."""


class AmbiguousHeader(RosterProblem):
    pass


def _read_sheet(root: Path, material: Material) -> bytes:
    if not 0 < material.size <= MAX_FILE_BYTES:
        raise RosterProblem("名单文件为空或超过 6 MiB")
    source = (root / material.storage_key).resolve(strict=True)
    if not source.is_relative_to(root.resolve(strict=True)) or not source.is_file():
        raise RosterProblem("名单原件位置无效")
    with source.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) != material.size or sha256(data).hexdigest() != material.sha256:
        raise RosterProblem("名单原件完整性检查失败")
    return data


def _csv_rows(data: bytes) -> Iterator[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("gb18030")
    if "\x00" in text:
        raise RosterProblem("CSV 含有无效字符")
    if any(len(line) > 64 * 1024 for line in StringIO(text, newline="")):
        raise RosterProblem("CSV 单行过长")
    first_lines = text.split("\n", 12)[:12]
    sep = max(
        (",", "\t", ";"),
        key=lambda delim: max(line.count(delim) for line in first_lines),
    )
    yield from csv.reader(StringIO(text, newline=""), delimiter=sep, strict=True)


def _check_archive(data: bytes) -> None:
    # Validate every XML part before openpyxl loads shared strings and styles.
    with ZipFile(BytesIO(data)) as archive:
        parts = archive.infolist()
        if (
            len(parts) > 256
            or sum(entry.file_size for entry in parts) > 20 * 1024 * 1024
        ):
            raise RosterProblem("Excel 展开后超过 20 MiB 或部件过多")
        if len({entry.filename for entry in parts}) != len(parts):
            raise RosterProblem("Excel 含重复部件")
        for entry in parts:
            if entry.flag_bits & 1 or entry.compress_type not in (
                ZIP_STORED,
                ZIP_DEFLATED,
            ):
                raise RosterProblem("Excel 含加密或不支持的压缩部件")
            content = archive.read(entry)
            if len(content) != entry.file_size:
                raise RosterProblem("Excel 部件长度异常")
            compact = content.replace(b"\x00", b"")
            if b"<!DOCTYPE" in compact or b"<!ENTITY" in compact:
                raise RosterProblem("Excel 含不受支持的 XML 声明")
            if entry.filename.lower().endswith((".xml", ".rels")) and (
                b"\x00" in content or content.count(b"<") > 600_000
            ):
                raise RosterProblem("Excel XML 内容过大或编码无效")


def _excel_value(value: object, kind: str, number_format: str) -> str:
    if value is None:
        return ""
    if kind in ("f", "e"):
        return "=" + str(value).removeprefix("=")
    if isinstance(value, str):
        return value
    if type(value) is int and 0 <= value < 10**15:
        if re.fullmatch(r"0{1,100}", number_format):
            return str(value).zfill(len(number_format))
        if number_format in ("General", "@"):
            return str(value)
    # Numeric rounding, dates and custom formats are unsafe identifiers.
    return "=" + str(value)


def _tables(
    data: bytes, kind: Literal["csv", "xlsx"]
) -> Iterator[tuple[str | None, Iterator[list[str]]]]:
    if kind == "csv":
        yield None, _csv_rows(data)
        return
    _check_archive(data)
    book = load_workbook(
        BytesIO(data), read_only=True, data_only=False, keep_links=False
    )
    try:
        if len(book.worksheets) > 12:
            raise RosterProblem("Excel 工作表超过 12 张")
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            if sheet.max_column and sheet.max_column > MAX_COLUMNS:
                raise RosterProblem("Excel 列数超过上限")
            sheet.reset_dimensions()
            yield (
                sheet.title,
                (
                    [
                        _excel_value(cell.value, cell.data_type, cell.number_format)
                        for cell in row
                    ]
                    for row in sheet.iter_rows(max_col=MAX_COLUMNS + 1)
                ),
            )
    finally:
        book.close()


def _header(row: list[str]) -> dict[int, str]:
    names = {
        i: _HEADERS[_normalize(value)]
        for i, value in enumerate(row)
        if _normalize(value) in _HEADERS
    }
    if "student_number" not in names.values() or "name" not in names.values():
        return {}
    if len(set(names.values())) != len(names):
        raise AmbiguousHeader("表头中有多个列对应同一字段，请核对列名")
    return names


def _sheet_rows(
    material: Material, data: bytes, kind: Literal["csv", "xlsx"]
) -> list[Piece]:
    results: list[Piece] = []
    total = 0
    for sheet, rows in _tables(data, kind):
        headers: list[str] = []
        columns: dict[int, str] = {}
        nonempty = 0
        for index, row in enumerate(rows, 1):
            total += 1
            if total > MAX_ROWS:
                raise RosterProblem(f"名单超过 {MAX_ROWS} 行")
            if len(row) > MAX_COLUMNS and (kind == "csv" or any(row[MAX_COLUMNS:])):
                raise RosterProblem(f"名单超过 {MAX_COLUMNS} 列")
            if not any(cell.strip() for cell in row):
                continue
            nonempty += 1
            if not columns:
                columns = _header(row)
                if columns:
                    headers = row
                elif nonempty >= 12:
                    raise AmbiguousHeader("未找到同时包含学号和姓名的表头")
                continue
            if row == headers:
                continue
            fields: list[Evidence] = []
            problem = None
            for column, field in columns.items():
                if column >= len(row) or not row[column].strip():
                    continue
                raw = row[column]
                value = raw.strip()
                if (
                    value.startswith(("=", "+", "@"))
                    or len(raw) > MAX_QUOTE
                    or "\x00" in raw
                ):
                    problem = "名单字段含公式、无效格式或超长内容，请核对原件"
                fields.append(
                    Evidence(
                        field=field,
                        value=value[:MAX_QUOTE],
                        quote=raw[:MAX_QUOTE],
                        file_id=material.file_id,
                        sha256=material.sha256,
                        method=kind,
                        sheet=sheet,
                        row=index,
                        cell=f"{get_column_letter(column + 1)}{index}",
                        header=headers[column][:100],
                    )
                )
            if not fields:
                continue
            if kind == "csv" and len(row) != len(headers):
                problem = "数据列数与表头不符，请核对该行"
            if not {"student_number", "name"} <= {field.field for field in fields}:
                problem = "名单该行缺少学号或姓名"
            results.append(Piece(fields, problem))
        if nonempty and not columns:
            raise AmbiguousHeader("未找到同时包含学号和姓名的表头")
    if not results:
        raise RosterProblem("名单没有可处理的数据行")
    return results


def _text_fields(text: str) -> Iterator[tuple[str, str, str]]:
    # Adjacent labels may share a line in a PDF or a Word table.
    labels = list(_LABEL_START.finditer(text))
    if len(labels) > MAX_DOCUMENT_FIELDS:
        raise RosterProblem("单份散件字段过多，请按学生拆分")
    for index, match in enumerate(labels):
        end = labels[index + 1].start() if index + 1 < len(labels) else len(text)
        value = re.split(r"[\n\r，,；;。|\t]", text[match.end() : end], maxsplit=1)[
            0
        ].strip()
        if value:
            if len(value) > MAX_QUOTE:
                raise RosterProblem("散件字段过长，请核对原件")
            quote_end = text.index(value, match.end()) + len(value)
            yield (
                _HEADERS[_normalize(match["label"])],
                value,
                text[match.start() : quote_end],
            )
    if not any(_HEADERS[_normalize(match["label"])] == "name" for match in labels):
        for match in _CERTIFICATE.finditer(text):
            yield "name", match[1], match[0]
    for match in _IDENTITY_LINE.finditer(text):
        yield "student_number", match["number"], match[0].strip()
        yield "name", match["name"], match[0].strip()


def _document(material: Material) -> Piece:
    if (
        len(material.blocks) > 500
        or sum(len(block.text) for block in material.blocks) > 512_000
    ):
        raise RosterProblem("单份散件超过 500 个段落或 512000 个字符")
    fields: list[Evidence] = []
    for block in material.blocks:
        if "\x00" in block.text:
            raise RosterProblem("散件正文含无效字符")
        if block.file_id not in (None, material.file_id) or block.sha256 not in (
            None,
            material.sha256,
        ):
            raise RosterProblem("散件原文引用与上传文件不一致")
        ocr = (
            block.ocr_confidence is not None
            or block.ocr_enhanced
            or block.parser not in (None, "native", "docx")
            or material.media_type.startswith("image/")
        )
        for field, value, quote in _text_fields(block.text):
            method = "ocr" if ocr else "native"
            if block.page_number is None and block.paragraph_id is None:
                method = "unverified"
            fields.append(
                Evidence(
                    field=field,
                    value=value,
                    quote=quote,
                    file_id=material.file_id,
                    sha256=material.sha256,
                    method=method,
                    parser=block.parser,
                    confidence=block.ocr_confidence,
                    page_number=block.page_number,
                    paragraph_id=block.paragraph_id,
                )
            )
            if len(fields) > MAX_DOCUMENT_FIELDS:
                raise RosterProblem("单份散件字段过多，请按学生拆分")
    if not fields:
        first = next((block for block in material.blocks if block.text.strip()), None)
        if first is None:
            raise RosterProblem("未取得散件正文，请核对文件或重新解析")
        plain = (
            _NAME_ONLY.fullmatch(first.text.strip())
            if len(material.blocks) == 1
            else None
        )
        if plain and plain[1] in ("证明", "在读证明", "登记表", "学生证明"):
            plain = None
        fields.append(
            Evidence(
                field="name" if plain else "document",
                value=plain[1] if plain else "",
                quote=first.text[:MAX_QUOTE],
                file_id=material.file_id,
                sha256=material.sha256,
                method="unverified",
                page_number=first.page_number,
                paragraph_id=first.paragraph_id,
                parser=first.parser,
            )
        )
    identities = {
        key: {item.value for item in fields if item.field == key}
        for key in ("student_number", "name")
    }
    if any(len(values) > 1 for values in identities.values()):
        return Piece(fields, "散件包含多名学生或多个身份，请先按人拆分")
    return Piece(fields)


def read_material(root: Path, material: Material) -> list[Piece]:
    suffix = Path(material.name).suffix.lower()
    if (
        suffix == ".xlsx"
        or material.media_type
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ):
        return _sheet_rows(material, _read_sheet(root, material), "xlsx")
    if suffix == ".csv" or material.media_type in ("text/csv", "application/csv"):
        return _sheet_rows(material, _read_sheet(root, material), "csv")
    return [_document(material)]
