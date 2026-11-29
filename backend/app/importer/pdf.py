"""PDF text extraction with limits. Scanned PDFs (almost no text layer) need OCR, which runs only
if ``pytesseract`` and the ``tesseract`` binary are installed; otherwise the import fails with a
clear message."""

from __future__ import annotations

import io
import shutil

from app.importer.errors import ImportRejected

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 30
MIN_CHARS_PER_PAGE = 40


def ocr_available() -> bool:
    """Whether OCR can run here."""
    try:
        import pytesseract  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return False
    return shutil.which("tesseract") is not None


def pdf_text(data: bytes) -> tuple[str, bool]:
    """(text, used_ocr). Raises ``ImportRejected`` on limits, bad files or unreadable scans."""
    if len(data) > MAX_BYTES:
        raise ImportRejected("pdf_too_large", "That PDF is larger than 10 MB.")
    if not data.startswith(b"%PDF"):
        raise ImportRejected("pdf_invalid", "That file isn't a PDF.")
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ImportRejected("pdf_encrypted", "That PDF is password-protected.")
        pages = reader.pages
        if len(pages) > MAX_PAGES:
            raise ImportRejected("pdf_too_many_pages", f"That PDF has more than {MAX_PAGES} pages.")
        text = "\n".join((p.extract_text() or "") for p in pages)
    except PdfReadError as e:
        raise ImportRejected("pdf_invalid", "That PDF couldn't be read.") from e
    if len(text.strip()) >= MIN_CHARS_PER_PAGE * max(1, len(pages)) // 2:
        return text, False
    if not ocr_available():
        raise ImportRejected(
            "pdf_scanned",
            "That PDF looks like a scan (no text layer), and OCR isn't installed "
            "on this server. Try a link or a text PDF.",
        )
    return _ocr(data), True  # pragma: no cover - needs tesseract


def _ocr(data: bytes) -> str:  # pragma: no cover - needs tesseract
    import pytesseract
    from pypdf import PdfReader

    out = []
    for page in PdfReader(io.BytesIO(data)).pages:
        for img in page.images:
            from PIL import Image

            out.append(pytesseract.image_to_string(Image.open(io.BytesIO(img.data))))
    return "\n".join(out)
