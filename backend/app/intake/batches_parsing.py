"""Read one bounded, verified original without an open database session."""

import csv
import re
from collections.abc import Sequence
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import BinaryIO

from openpyxl import load_workbook
from pydantic import TypeAdapter

from ..materials.parsing import AttachmentText, attachment_text
from .contracts import Material
from .storage import CSV, XLSX, csv_text, open_verified

MAX_ROWS = 10_000
MAX_COLUMNS = 256
MAX_TEXT = 2_000_000
BLOCKS = TypeAdapter(list[AttachmentText])


@dataclass(frozen=True)
class Original:
    file_id: str
    name: str
    media_type: str
    storage_key: str
    sha256: str
    size: int
    cached: list[dict[str, object]] | None


def _spreadsheet(stream: BinaryIO, original: Original) -> list[AttachmentText]:
    blocks: list[AttachmentText] = []
    text_size = 0

    def record(values: Sequence[object], position: str) -> None:
        nonlocal text_size
        if len(values) > MAX_COLUMNS or len(blocks) >= MAX_ROWS:
            raise ValueError("表格超出处理上限")
        if not any(value is not None and str(value).strip() for value in values):
            return
        output = StringIO()
        csv.writer(output).writerow(values)
        text = output.getvalue().rstrip("\r\n")
        text_size += len(text)
        if text_size > MAX_TEXT:
            raise ValueError("材料正文过长")
        blocks.append(
            AttachmentText(
                file_id=original.file_id,
                paragraph_id=position,
                page_number=None,
                text=text,
                parser="csv" if original.media_type == CSV else "xlsx",
                sha256=original.sha256,
                reusable=True,
            )
        )

    if original.media_type == CSV:
        contents = csv_text(stream.read())
        dialect = "excel-tab" if "\t" in contents.split("\n", 1)[0] else "excel"
        for number, row in enumerate(
            csv.reader(StringIO(contents), dialect, strict=True), 1
        ):
            if number > MAX_ROWS:
                raise ValueError("表格行数过多")
            record(row, f"row:{number}")
        return blocks

    workbook = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
    try:
        if len(workbook.worksheets) > 30:
            raise ValueError("工作表数量过多")
        for sheet in workbook.worksheets:
            if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
                raise ValueError("工作表过大")
            if sheet.sheet_state != "visible":
                continue
            for number, cells in enumerate(sheet.iter_rows(), 1):
                if number > MAX_ROWS:
                    raise ValueError("工作表行数过多")
                values: list[object] = []
                for cell in cells:
                    value = cell.value
                    pattern = cell.number_format or ""
                    if (
                        type(value) is int
                        and value >= 0
                        and re.fullmatch(r"0{1,100}", pattern)
                    ):
                        value = str(value).zfill(len(pattern))
                    values.append(value)
                record(values, f"{sheet.title}!{number}")
    finally:
        workbook.close()
    return blocks


def parse_original(root: Path, original: Original) -> Material:
    with open_verified(
        root, original.storage_key, original.size, original.sha256
    ) as stream:
        if original.cached:
            blocks = BLOCKS.validate_python(original.cached)
        elif original.media_type in (CSV, XLSX):
            blocks = _spreadsheet(stream, original)
        else:
            blocks = attachment_text(
                {
                    "id": original.file_id,
                    "storage_key": original.storage_key,
                    "sha256": original.sha256,
                    "media_type": original.media_type,
                    "name": original.name,
                },
                root,
            )
    if not blocks or sum(len(block.text) for block in blocks) > MAX_TEXT:
        raise ValueError("未提取到有效正文或正文过长")
    if any(
        block.file_id != original.file_id or block.sha256 not in (None, original.sha256)
        for block in blocks
    ):
        raise ValueError("正文与原件引用不符")
    return Material(
        original.file_id,
        original.name,
        original.media_type,
        original.storage_key,
        original.sha256,
        original.size,
        blocks,
    )
