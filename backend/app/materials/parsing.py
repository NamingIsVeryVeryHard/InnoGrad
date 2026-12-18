from __future__ import annotations

import hashlib
import re
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pypdf import PdfReader

from ..ocr import client as document_ocr
from ..ocr import mineru
from ..ocr.tesseract import recognize_page
from .facts import PipelineError

_UUID_TEXT = re.compile(
    r"\b(?:[0-9a-f]\s*){8}-\s*(?:(?:[0-9a-f]\s*){4}-\s*){3}"
    r"(?:[0-9a-f]\s*){11}[0-9a-f]\b",
    re.IGNORECASE,
)


def parse_pdf(
    pdf: bytes, document_id: str, force_ocr: bool = False
) -> list[dict[str, Any]]:
    if len(pdf) < 5 or not pdf.startswith(b"%PDF-"):
        raise PipelineError("仅支持有效 PDF")
    try:
        reader = PdfReader(BytesIO(pdf))
    except Exception as exc:
        raise PipelineError("PDF 无法读取") from exc
    if reader.is_encrypted or len(reader.pages) < 1 or len(reader.pages) > 40:
        raise PipelineError("PDF 页数必须为 1—40，且不能加密")
    deadline = time.monotonic() + document_ocr.OCR_BUDGET_SECONDS
    remote = mineru.extract_pages(
        pdf,
        "application/pdf",
        len(reader.pages),
        document_ocr.OCR_BUDGET_SECONDS,
        force_ocr=force_ocr,
    )
    native_pages = {}
    for number, page in enumerate(reader.pages, 1):
        if number in remote:
            continue
        try:
            native_pages[number] = (page.extract_text() or "").strip()
        except Exception:
            native_pages[number] = ""
    local_pages = [
        number for number, text in native_pages.items() if force_ocr or len(text) < 40
    ]
    rapid = {}
    if local_pages and document_ocr.ocr_available():
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "material.pdf"
            path.write_bytes(pdf)
            try:
                results = document_ocr.recognize(
                    path, local_pages, timeout=max(0, deadline - time.monotonic())
                )
                rapid = {
                    page["page_number"]: page
                    for page in results
                    if page["text"].strip()
                }
            except document_ocr.DocumentTextError:
                pass
    pages: list[dict[str, Any]] = []
    for number in range(1, len(reader.pages) + 1):
        confidence = None
        if number in remote:
            text, method, quality = remote[number], mineru.PARSER_VERSION, "review"
        elif number in rapid:
            text = rapid[number]["text"]
            confidence = rapid[number]["confidence"]
            method, quality = document_ocr.OCR_VERSION, "review"
        else:
            text, method = native_pages[number], "native"
            quality = "failed" if number in local_pages else "accepted"
            if number in local_pages:
                recognized = recognize_page(pdf, number)
                if recognized:
                    text, method, quality = recognized, "tesseract", "review"
        if method != "native":
            text = _UUID_TEXT.sub(lambda match: re.sub(r"\s+", "", match[0]), text)
        pages.append(
            {
                "id": f"{document_id}:p{number}",
                "document_id": document_id,
                "number": number,
                "text": text,
                "method": method,
                "quality": quality,
                "confidence": confidence,
            }
        )
    if sum(len(p["text"]) for p in pages) > 120000:
        raise PipelineError("单次材料超过 120000 字符，请拆分材料")
    return pages


def parse_file(meta, root, ocr_timeout=document_ocr.OCR_BUDGET_SECONDS, progress=None):
    data = (Path(root) / meta["storage_key"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise ValueError("附件完整性检查失败")
    blocks, limitations = [], []
    media_type = meta["media_type"]
    deadline = time.monotonic() + ocr_timeout
    if media_type == "application/pdf":
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > 200:
            return [], ["PDF 加密或超过 200 页解析上限，需人工核对"]
        remote = mineru.extract_pages(data, media_type, len(reader.pages), ocr_timeout)
        scanned_pages = []
        for number, page in enumerate(reader.pages, 1):
            if number in remote:
                blocks.append(_mineru_block(meta["id"], number, remote[number]))
                continue
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            if len(re.sub(r"\W", "", text)) < 30:
                scanned_pages.append(number)
            if text.strip():
                blocks.append(
                    {
                        "file_id": meta["id"],
                        "page_number": number,
                        "paragraph_id": None,
                        "text": text,
                        "parser": "native",
                    }
                )
        if scanned_pages:
            try:
                if progress:
                    progress("ocr", file_id=meta["id"], pages=len(scanned_pages))
                results = document_ocr.recognize(
                    Path(root) / meta["storage_key"],
                    scanned_pages,
                    timeout=max(0, deadline - time.monotonic()),
                )
                by_page = {r["page_number"]: r for r in results}
                for number in scanned_pages:
                    page = by_page.get(number, {})
                    text = page.get("text", "")
                    existing = next(
                        (b for b in blocks if b["page_number"] == number), None
                    )
                    if len(re.sub(r"\W", "", text)) >= 8 and len(text) > len(
                        (existing or {}).get("text", "")
                    ):
                        if existing:
                            blocks.remove(existing)
                        blocks.append(
                            {
                                "file_id": meta["id"],
                                "page_number": number,
                                "paragraph_id": None,
                                "text": text,
                                "parser": document_ocr.OCR_VERSION,
                                "ocr_confidence": page["confidence"],
                                "ocr_enhanced": page.get("enhanced", False),
                            }
                        )
                        if page["confidence"] < 0.85:
                            limitations.append(
                                f"第 {number} 页OCR置信度偏低，数字与专有名词请核对原件"
                            )
                    elif not existing:
                        limitations.append(
                            f"第 {number} 页OCR未识别到足够文字，可能是空白页、手写或模糊页面，请核对原件"
                        )
            except document_ocr.DocumentTextError as exc:
                limitations.append(str(exc))
        blocks.sort(key=lambda b: b["page_number"])
    elif meta["media_type"].endswith("wordprocessingml.document"):
        with zipfile.ZipFile(Path(root) / meta["storage_key"]) as doc:
            info = doc.getinfo("word/document.xml")
            if info.file_size > 10 * 1024 * 1024:
                return [], ["DOCX 正文超过解析上限"]
            xml = doc.read("word/document.xml")
            if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                raise ValueError("不接受包含外部实体的文档")
            tree = ET.fromstring(xml)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            for index, paragraph in enumerate(tree.findall(".//w:p", ns), 1):
                text = "".join(t.text or "" for t in paragraph.findall(".//w:t", ns))
                if text.strip():
                    blocks.append(
                        {
                            "file_id": meta["id"],
                            "page_number": None,
                            "paragraph_id": f"p-{index}",
                            "text": text,
                        }
                    )
    elif media_type in ("image/png", "image/jpeg"):
        remote = mineru.extract_pages(data, media_type, 1, ocr_timeout)
        if 1 in remote:
            return [_mineru_block(meta["id"], 1, remote[1])], []
        try:
            if progress:
                progress("ocr", file_id=meta["id"], pages=1)
            result = document_ocr.recognize(
                Path(root) / meta["storage_key"],
                timeout=max(0, deadline - time.monotonic()),
            )[0]
            if len(re.sub(r"\W", "", result["text"])) >= 8:
                blocks.append(
                    {
                        "file_id": meta["id"],
                        "page_number": 1,
                        "paragraph_id": None,
                        "text": result["text"],
                        "parser": document_ocr.OCR_VERSION,
                        "ocr_confidence": result["confidence"],
                        "ocr_enhanced": result.get("enhanced", False),
                    }
                )
                if result["confidence"] < 0.85:
                    limitations.append("图片OCR置信度偏低，数字与专有名词请核对原件")
            else:
                limitations.append("图片OCR未识别到足够文字，请上传清晰图片或原始Word")
        except document_ocr.DocumentTextError as exc:
            limitations.append(str(exc))
    else:
        limitations.append("当前附件类型不支持文字解析")
    if not blocks and not limitations:
        limitations.append("未提取到可用正文，需人工核对")
    return blocks, limitations


def _mineru_block(file_id, number, text):
    return {
        "file_id": file_id,
        "page_number": number,
        "paragraph_id": None,
        "text": text,
        "parser": mineru.PARSER_VERSION,
    }


class AttachmentText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    page_number: int | None = Field(ge=1)
    paragraph_id: str | None = Field(min_length=1)
    file_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    parser: str | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None
    )
    ocr_confidence: float | None = Field(
        default=None, allow_inf_nan=False, exclude_if=lambda value: value is None
    )
    ocr_enhanced: bool | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    sha256: str | None = Field(default=None, exclude_if=lambda value: value is None)
    reusable: bool = False


class _FileMeta(BaseModel):
    id: str = Field(min_length=1)
    sha256: str = Field(min_length=1)
    storage_key: str = Field(min_length=1)


_ATTACHMENT_TEXT_LIST = TypeAdapter(list[AttachmentText])


def attachment_text(meta: dict[str, str], root: str | Path) -> list[AttachmentText]:
    """Parse an attachment and mark complete, warning-free blocks reusable."""
    blocks, limitations = cast(
        tuple[list[dict[str, Any]], list[str]], parse_file(meta, root)
    )
    reusable = not limitations
    return _ATTACHMENT_TEXT_LIST.validate_python(
        [
            {
                **block,
                "sha256": meta["sha256"] if reusable else None,
                "reusable": reusable,
            }
            for block in blocks
        ]
    )


def _is_reusable_block(
    block: AttachmentText, file_id: str, expected_sha256: str
) -> bool:
    if (
        not block.reusable
        or block.file_id != file_id
        or block.sha256 != expected_sha256
        or not block.text.strip()
        or (block.page_number is None and block.paragraph_id is None)
    ):
        return False
    if block.ocr_confidence is not None:
        return (
            block.ocr_confidence >= 0.85
            and block.ocr_enhanced is not None
            and block.parser is not None
        )
    return block.ocr_enhanced is None


def reusable_blocks(
    meta: Any,
    root: Any,
    cached_by_file: Mapping[str, Sequence[object]] | None,
) -> list[dict[str, object]] | None:
    """Return verified parse_file-shaped blocks if cached blocks are complete and intact."""
    if not cached_by_file or not isinstance(root, (str, Path)):
        return None
    try:
        file_meta = _FileMeta.model_validate(meta, strict=True)
    except ValidationError:
        return None
    cached = cached_by_file.get(file_meta.id)
    if not cached:
        return None
    try:
        validated = _ATTACHMENT_TEXT_LIST.validate_python(cached, strict=True)
    except ValidationError:
        return None
    if not validated or not all(
        _is_reusable_block(block, file_meta.id, file_meta.sha256) for block in validated
    ):
        return None
    data = (Path(root) / file_meta.storage_key).read_bytes()
    if hashlib.sha256(data).hexdigest() != file_meta.sha256:
        raise ValueError("附件完整性检查失败")
    return [block.model_dump(exclude={"sha256", "reusable"}) for block in validated]
