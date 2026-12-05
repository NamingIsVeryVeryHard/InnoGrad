"""Single-process PDFium + Chinese/English CPU OCR. Reads a local path on stdin."""
import json
import math
import sys

MAX_SIDE = 2400
MAX_IMAGE_PIXELS = 40_000_000


def _recognize_image(image, engine):
    import numpy as np
    from PIL import ImageOps, ImageEnhance

    def run(candidate):
        # RapidOCR expects BGR numpy input. Image/PDF orientation is applied before here.
        array = np.asarray(candidate.convert("RGB"))[:, :, ::-1].copy()
        rows, _ = engine(array)
        accepted = []
        for _, text, score in rows or []:
            score = float(score)
            if math.isfinite(score) and score >= 0.65 and str(text).strip():
                accepted.append((str(text).strip(), score))
        text = "\n".join(t for t, _ in accepted)
        confidence = sum(len(t) * s for t, s in accepted) / max(1, sum(len(t) for t, _ in accepted))
        return {"text": text, "confidence": round(confidence, 4), "line_count": len(accepted)}

    baseline = run(image)
    # Do not crop margins: names, affiliation, credits and page numbers can be there.
    enhanced = False
    if len(baseline["text"]) < 50 or baseline["confidence"] < 0.85:
        alternative = ImageEnhance.Contrast(ImageOps.autocontrast(image.convert("L"))).enhance(1.15)
        candidate = run(alternative)
        if len(candidate["text"]) * candidate["confidence"] > len(baseline["text"]) * baseline["confidence"]:
            baseline, enhanced = candidate, True
    return {**baseline, "enhanced": enhanced}


def recognize_document(path, pages):
    import pypdfium2 as pdfium
    from PIL import Image, ImageOps
    from rapidocr_onnxruntime import RapidOCR

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1,
                      det_use_cuda=False, cls_use_cuda=False, rec_use_cuda=False)
    results = []
    if pages is not None:
        if len(pages) > 30 or any(not isinstance(p, int) or p < 1 for p in pages):
            raise ValueError("Invalid OCR page selection")
        with pdfium.PdfDocument(path) as document:
            for number in pages:
                page = document[number - 1]
                try:
                    width, height = page.get_size()
                    if not width or not height:
                        raise ValueError("Invalid PDF page dimensions")
                    scale = min(3.0, MAX_SIDE / max(width, height))
                    bitmap = page.render(scale=scale)
                    try:
                        image = bitmap.to_pil().copy()
                        try:
                            result = _recognize_image(image, engine)
                        finally:
                            image.close()
                    finally:
                        bitmap.close()
                    results.append({"page_number": number, **result})
                finally:
                    page.close()
    else:
        with Image.open(path) as original:
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise ValueError("Image too large")
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            try:
                results.append({"page_number": 1, **_recognize_image(image, engine)})
            finally:
                image.close()
    return results


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.read(8192))
        result = recognize_document(request["path"], request["pages"])
        print("OCR_RESULT:" + json.dumps(result, ensure_ascii=False))
    except Exception as exc:
        # No document contents or local paths in logs.
        print("Local OCR failed: " + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
