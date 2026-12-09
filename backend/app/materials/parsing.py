from __future__ import annotations

from io import BytesIO
import hashlib
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from pypdf import PdfReader

from ..ocr import client as document_ocr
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
    pages: list[dict[str, Any]] = []
    for number, page in enumerate(reader.pages, 1):
        try:
            native = (page.extract_text() or "").strip()
        except Exception:
            native = ""
        needs_ocr = force_ocr or len(native) < 40
        text, method, quality = (
            native,
            "native",
            "accepted" if not needs_ocr else "failed",
        )
        confidence = None
        if needs_ocr:
            recognized = recognize_page(pdf, number)
            if recognized:
                text = _UUID_TEXT.sub(lambda match: re.sub(r"\s+", "", match[0]), recognized)
                method, quality = "tesseract", "review"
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
    if meta["media_type"] == "application/pdf":
        reader = PdfReader(Path(root) / meta["storage_key"])
        if reader.is_encrypted or len(reader.pages) > 200:
            return [], ["PDF 加密或超过 200 页解析上限，需人工核对"]
        scanned_pages = []
        for number, page in enumerate(reader.pages, 1):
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
                    Path(root) / meta["storage_key"], scanned_pages, timeout=ocr_timeout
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
    elif meta["media_type"] in ("image/png", "image/jpeg"):
        try:
            if progress:
                progress("ocr", file_id=meta["id"], pages=1)
            result = document_ocr.recognize(
                Path(root) / meta["storage_key"], timeout=ocr_timeout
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
