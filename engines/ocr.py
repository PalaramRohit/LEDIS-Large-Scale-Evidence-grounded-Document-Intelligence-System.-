"""Page-local OCR policy and bounded Tesseract calls."""

import math
import shutil
from collections import Counter

import pymupdf
from PIL import Image

from core.config import Config


def needs_ocr(page: pymupdf.Page, native: str, config: Config) -> bool:
    """Look for image evidence, including scans with a short native header."""
    bounds = page.rect * page.derotation_matrix
    area = max(1, bounds.get_area())
    image_area = sum(
        (pymupdf.Rect(image["bbox"]) & bounds).get_area()
        for image in page.get_image_info()
    )
    useful = sum(char.isalnum() for char in native)
    if image_area:
        return useful < config.ocr_min_chars or image_area / area >= config.ocr_image_fraction
    # Text converted to paths or missing Unicode mappings can also need OCR.
    if not useful:
        return any(kind in {"fill-text", "stroke-text", "fill-path", "stroke-path"}
                   for kind, _ in page.get_bboxlog())
    return False


def recognize(page: pymupdf.Page, config: Config) -> str:
    """Render grayscale at the requested DPI or report why OCR cannot run."""
    if not config.ocr_enabled:
        raise RuntimeError("OCR disabled for a page requiring recognition")
    executable = shutil.which(config.tesseract_cmd)
    if executable is None:
        raise FileNotFoundError(f"Tesseract executable unavailable: {config.tesseract_cmd}")

    scale = config.ocr_dpi / 72
    width = math.ceil(page.rect.width * scale)
    height = math.ceil(page.rect.height * scale)
    if width * height > config.ocr_max_pixels:
        raise ValueError(f"OCR render exceeds {config.ocr_max_pixels} pixels")

    import pytesseract

    pix = page.get_pixmap(dpi=config.ocr_dpi, colorspace=pymupdf.csGRAY, alpha=False)
    with Image.frombytes("L", (pix.width, pix.height), pix.samples) as image:
        del pix
        previous = pytesseract.pytesseract.tesseract_cmd
        try:
            pytesseract.pytesseract.tesseract_cmd = executable
            text = pytesseract.image_to_string(
                image, lang=config.ocr_language, timeout=config.ocr_timeout_seconds,
                config=f"--dpi {config.ocr_dpi}",
            )
        finally:
            pytesseract.pytesseract.tesseract_cmd = previous
    if not text.strip():
        raise ValueError("OCR returned no readable text")
    return text


def merge_text(native: str, recognized: str) -> str:
    """Retain the native string verbatim and append only new OCR lines."""
    if not native.strip():
        return native + recognized
    native_lines = Counter(" ".join(line.split()) for line in native.splitlines())
    additions = []
    for line in recognized.splitlines():
        key = " ".join(line.split())
        if native_lines[key]:
            native_lines[key] -= 1
        elif key:
            additions.append(line)
    if not additions:
        return native
    return native + ("" if native.endswith("\n") else "\n") + "\n".join(additions)
