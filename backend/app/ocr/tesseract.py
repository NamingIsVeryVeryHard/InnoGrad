import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def recognize_page(pdf: bytes, number: int) -> str:
    """用 pdftoppm 渲染指定 PDF 页，再用本机 Tesseract 识别文字。"""
    ppm = os.getenv("MATERIAL_PDFTOPPM_BIN", "pdftoppm")
    tess = os.getenv("MATERIAL_TESSERACT_BIN", "tesseract")
    if not shutil.which(ppm) or not shutil.which(tess):
        return ""
    lang = os.getenv("MATERIAL_OCR_LANG", "chi_sim+eng")
    timeout = max(1, min(int(os.getenv("MATERIAL_OCR_TIMEOUT_SECONDS", "180")), 600))
    with tempfile.TemporaryDirectory(prefix="innograd-ocr-") as directory:
        source = Path(directory) / "source.pdf"
        prefix = Path(directory) / "page"
        source.write_bytes(pdf)
        try:
            rendered = subprocess.run(
                [
                    ppm,
                    "-f",
                    str(number),
                    "-l",
                    str(number),
                    "-singlefile",
                    "-png",
                    "-r",
                    "180",
                    str(source),
                    str(prefix),
                ],
                capture_output=True,
                timeout=timeout,
                check=True,
            )
            del rendered
            image = prefix.with_suffix(".png")
            if not image.exists():
                return ""
            result = subprocess.run(
                [tess, str(image), "stdout", "-l", lang],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError, ValueError):
            return ""
