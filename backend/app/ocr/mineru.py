"""Extract text with page provenance via the school's MinerU instance."""

import json
import logging
import os
from uuid import uuid4

import httpx

PARSER_VERSION = "mineru-http-1"
logger = logging.getLogger(__name__)


def extract_pages(data, media_type, page_count, timeout, *, force_ocr=False):
    base = os.getenv("MINERU_BASE_URL", "").strip().rstrip("/")
    if not base or timeout <= 0:
        return {}
    extension = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg"}[media_type]
    stem = f"material-{uuid4().hex}"
    try:
        endpoint = base + os.getenv("MINERU_FILE_PARSE_PATH", "/file_parse")
        limit = min(timeout, float(os.getenv("MINERU_TIMEOUT_MS", "30000")) / 1000)
        if limit <= 0:
            return {}
        fields = {
            "backend": os.getenv("MINERU_BACKEND", "hybrid-http-client"),
            "server_url": os.getenv("MINERU_SERVER_URL", "http://127.0.0.1:30000"),
            "parse_method": "ocr" if force_ocr else os.getenv("MINERU_PARSE_METHOD", "auto"),
            "lang_list": os.getenv("MINERU_LANG_LIST", "ch"),
            "formula_enable": os.getenv("MINERU_FORMULA_ENABLE", "1") in ("1", "true"),
            "table_enable": os.getenv("MINERU_TABLE_ENABLE", "1") in ("1", "true"),
            "return_md": "false",
            "return_content_list": "true",
            "response_format_zip": "false",
            "output_dir": os.getenv("MINERU_OUTPUT_DIR", "/tmp/mineru-output"),
        }
        key = os.getenv("MINERU_API_KEY")
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        # Avoid forwarding student attachments through an ambient HTTP proxy.
        with httpx.Client(trust_env=False, follow_redirects=False,
                          timeout=httpx.Timeout(limit, connect=min(limit, 3))) as client:
            response = client.post(endpoint, files={"files": (f"{stem}.{extension}", data, media_type)},
                                   data=fields, headers=headers)
        response.raise_for_status()
        payload = response.json()
        result = payload["results"][stem]
        items = result["content_list"]
        if isinstance(items, str):
            items = json.loads(items)
        if not isinstance(items, list):
            raise ValueError("Invalid content list")
    except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, ValueError) as exc:
        logger.info("MinerU request failed, using local parsing (%s)", type(exc).__name__)
        return {}

    lines = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        index = item.get("page_idx")
        text = item.get("text")
        if type(index) is int and 0 <= index < page_count and isinstance(text, str) and text.strip():
            lines.setdefault(index + 1, []).append(text.strip())
    return {number: "\n".join(blocks) for number, blocks in lines.items()}
