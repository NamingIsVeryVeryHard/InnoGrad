import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.ocr import client as document_ocr
from app.materials.parsing import parse_file
from app.assessments.agent import safe_error


def metadata(path, media_type="application/pdf"):
    return {"id": "fixture-file", "name": path.name, "storage_key": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "media_type": media_type}


def mixed_pdf(path):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 14 Tf 40 700 Td (Original searchable text should be preserved without calling OCR.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_blank_page(width=600, height=800)
    writer.write(path)


def test_mixed_pdf_only_ocr_missing_pages(tmp_path, monkeypatch):
    path = tmp_path / "mixed.pdf"
    mixed_pdf(path)
    calls = []
    def recognize(path, pages=None, **kwargs):
        calls.append(pages)
        return [{"page_number": 2, "text": "合成扫描页：博士二年级，完成课程32学分。", "confidence": 0.98}]
    monkeypatch.setattr(document_ocr, "recognize", recognize)
    blocks, limitations = parse_file(metadata(path), tmp_path)
    assert calls == [[2]] and not limitations
    assert [b["page_number"] for b in blocks] == [1, 2]
    assert blocks[0]["text"].startswith("Original searchable text")
    assert blocks[1]["ocr_confidence"] == 0.98


def test_no_text_reports_parsing_error_not_model_error():
    message = safe_error(document_ocr.DocumentTextError("附件未提取到正文"))
    assert "尚未进入模型评分" in message
    assert "引用未通过" not in message


def test_disabled_and_page_limit(monkeypatch):
    monkeypatch.setenv("OCR_ENABLED", "0")
    assert document_ocr.ocr_available() is False
    with pytest.raises(document_ocr.DocumentTextError, match="未启用"):
        document_ocr.recognize("unused.pdf", [1])
    monkeypatch.setattr(document_ocr, "ocr_available", lambda: True)
    with pytest.raises(document_ocr.DocumentTextError, match="超过30页"):
        document_ocr.recognize("unused.pdf", list(range(1, 32)))


def test_ocr_timeout_is_bounded_and_credentials_not_inherited(monkeypatch):
    monkeypatch.setattr(document_ocr, "ocr_available", lambda: True)
    monkeypatch.setenv("AI_API_KEY", "test-secret")
    def run(*args, **kwargs):
        assert kwargs["timeout"] <= 120
        assert "AI_API_KEY" not in kwargs["env"]
        assert kwargs.get("shell") is not True
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(document_ocr.DocumentTextError, match="超时"):
        document_ocr.recognize("unused.pdf", [1], timeout=999)


def test_low_confidence_is_visible(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=600, height=800)
    writer.write(path)
    monkeypatch.setattr(document_ocr, "recognize", lambda *a, **kw: [{"page_number": 1, "text": "合成扫描报告：课程学习已经完成", "confidence": 0.7}])
    blocks, limits = parse_file(metadata(path), tmp_path)
    assert blocks[0]["parser"].startswith("rapidocr")
    assert any("置信度偏低" in x for x in limits)


def test_empty_ocr_does_not_invent_text(tmp_path, monkeypatch):
    path = tmp_path / "empty.png"
    path.write_bytes(b"synthetic-image")
    monkeypatch.setattr(document_ocr, "recognize", lambda *a, **kw: [{"page_number": 1, "text": "", "confidence": 0}])
    blocks, limits = parse_file(metadata(path, "image/png"), tmp_path)
    assert not blocks and "未识别到足够文字" in limits[0]


def test_ocr_failure_retains_native_text(tmp_path, monkeypatch):
    path = tmp_path / "mixed.pdf"
    mixed_pdf(path)
    def fail(*args, **kwargs):
        raise document_ocr.DocumentTextError("OCR识别超时")
    monkeypatch.setattr(document_ocr, "recognize", fail)
    blocks, limits = parse_file(metadata(path), tmp_path)
    assert len(blocks) == 1 and blocks[0]["page_number"] == 1
    assert "超时" in limits[0]


def test_tampered_file_never_enters_ocr(tmp_path, monkeypatch):
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"bad")
    meta = {**metadata(path), "sha256": "0" * 64}
    monkeypatch.setattr(document_ocr, "recognize", lambda *a, **kw: pytest.fail("OCR must not run"))
    with pytest.raises(ValueError, match="完整性"):
        parse_file(meta, tmp_path)


def test_local_scanned_pdf_and_image_roundtrip(tmp_path):
    if not document_ocr.ocr_available():
        pytest.skip("Install OCR dependencies for the real CPU smoke test")
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("RGB", (1200, 700), "white")
    fonts = [
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    ]
    font_path = next((p for p in fonts if p.exists()), None)
    if not font_path:
        pytest.skip("Synthetic test needs a known font")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(font_path), 40)
    draw.text((60, 100), "Annual Report 2026", font=font, fill="black")
    draw.text((60, 220), "Course credits: 32", font=font, fill="black")
    draw.text((60, 340), "Literature reading: 60 papers", font=font, fill="black")
    if font_path.name in ("msyh.ttc", "Arial Unicode.ttf"):
        draw.text((60, 460), "博士年度报告 课程学习 文献阅读", font=font, fill="black")
    pdf_path, png_path = tmp_path / "scan.pdf", tmp_path / "scan.png"
    image.save(pdf_path, "PDF", resolution=144)
    image.save(png_path)
    image.close()
    assert not PdfReader(pdf_path).pages[0].extract_text()
    for path, mime in ((pdf_path, "application/pdf"), (png_path, "image/png")):
        blocks, limits = parse_file(metadata(path, mime), tmp_path)
        assert blocks and not limits
        text = " ".join(b["text"] for b in blocks)
        assert "2026" in text and "32" in text and "60" in text
        assert blocks[0]["page_number"] == 1 and blocks[0]["ocr_confidence"] > 0.85


@pytest.mark.parametrize("remote_result", ["complete", "partial", "timeout", "empty"])
def test_mineru_first_then_rapidocr(tmp_path, monkeypatch, remote_result):
    import httpx
    from app.ocr import mineru

    path = tmp_path / "mixed.pdf"
    mixed_pdf(path)
    monkeypatch.setenv("MINERU_BASE_URL", "http://mineru.test")
    requests = []

    class FakeClient:
        def __init__(self, **kwargs):
            assert not kwargs["follow_redirects"]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, endpoint, files, data, headers):
            filename, content, media_type = files["files"]
            requests.append(endpoint)
            assert content == path.read_bytes()
            assert media_type == "application/pdf"
            assert data["return_content_list"] == "true"
            if remote_result == "timeout":
                raise httpx.ReadTimeout("simulated timeout")
            pages = []
            if remote_result in ("complete", "partial"):
                pages.append({"page_idx": 0, "text": "MinerU page one"})
            if remote_result == "complete":
                pages.append({"page_idx": 1, "text": "MinerU page two"})
            return httpx.Response(200, request=httpx.Request("POST", endpoint), json={
                "results": {Path(filename).stem: {"content_list": json.dumps(pages)}},
            })

    calls = []

    def recognize(path, pages=None, **kwargs):
        calls.append(pages)
        return [{"page_number": 2, "text": "Local OCR page two", "confidence": 0.99}]

    monkeypatch.setattr(mineru.httpx, "Client", FakeClient)
    monkeypatch.setattr(document_ocr, "recognize", recognize)
    blocks, limits = parse_file(metadata(path), tmp_path)
    assert requests == ["http://mineru.test/file_parse"]
    assert not limits
    assert [block["page_number"] for block in blocks] == [1, 2]
    if remote_result == "complete":
        assert not calls
        assert all(b["parser"] == mineru.PARSER_VERSION for b in blocks)
    else:
        assert calls == [[2]]
        assert blocks[1]["parser"] == document_ocr.OCR_VERSION
        assert blocks[0]["parser"] == (mineru.PARSER_VERSION if remote_result == "partial" else "native")
