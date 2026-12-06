"""Local OCR in a bounded subprocess; no network service or model API involved."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

OCR_VERSION = "rapidocr-1.4.4-pdfium-v1"
OCR_MAX_PAGES = 30
OCR_BUDGET_SECONDS = 120


class DocumentTextError(ValueError):
    pass


def ocr_available():
    return os.getenv("OCR_ENABLED", "1") != "0" and all(
        importlib.util.find_spec(name) is not None
        for name in ("rapidocr_onnxruntime", "pypdfium2", "PIL")
    )


def recognize(path, pages=None, timeout=OCR_BUDGET_SECONDS):
    if not ocr_available():
        raise DocumentTextError("本机OCR未启用或依赖未安装，请安装backend/requirements.lock.txt后重启Worker")
    if pages is not None and len(pages) > OCR_MAX_PAGES:
        raise DocumentTextError(f"需要OCR的页数超过{OCR_MAX_PAGES}页，请拆分材料后重试")
    if timeout <= 0:
        raise DocumentTextError("本次材料OCR已达到120秒处理时限，请拆分材料")
    payload = {"path": str(Path(path).resolve()), "pages": pages}
    environment = {key: value for key, value in os.environ.items()
                   if not any(word in key.upper() for word in ("API_KEY", "TOKEN", "SECRET", "PASSWORD"))}
    environment["PYTHONUTF8"] = "1"
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        result = subprocess.run(
            [sys.executable, "-m", "app.ocr.worker"], input=json.dumps(payload),
            text=True, encoding="utf-8", capture_output=True,
            cwd=Path(__file__).resolve().parents[2], env=environment,
            timeout=min(timeout, OCR_BUDGET_SECONDS), **options,
        )
    except subprocess.TimeoutExpired as exc:
        raise DocumentTextError("OCR识别超时，请拆分PDF、降低图片分辨率或上传可搜索PDF") from exc
    if result.returncode != 0:
        raise DocumentTextError("本机OCR执行失败，请检查文件是否损坏及OCR依赖是否完整")
    if len(result.stdout.encode("utf-8")) > 2 * 1024 * 1024:
        raise DocumentTextError("OCR输出超过安全上限，请拆分材料")
    lines = [line for line in result.stdout.splitlines() if line.startswith("OCR_RESULT:")]
    if len(lines) != 1:
        raise DocumentTextError("本机OCR没有返回有效结果")
    output = json.loads(lines[0][len("OCR_RESULT:"):])
    if not isinstance(output, list) or len(output) > OCR_MAX_PAGES:
        raise DocumentTextError("本机OCR返回了无效页数")
    return output
