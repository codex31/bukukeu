"""PDF text extraction (pypdf preferred, layout mode, OCR fallback)."""
import io
import os
import re
import shutil
import subprocess
import tempfile
from .config import MAX_PAGES


def _join_pages(pages_text):
    lines, line_pages = [], []
    for _pi, _pt in enumerate(pages_text):
        for _ln in (_pt or "").splitlines():
            lines.append(_ln)
            line_pages.append(_pi + 1)
    return "\n".join(lines), line_pages


def _ocr_pdf(data, total_pages=0):
    # ponytail: ENG-only, 200dpi, first 50 pages — scanned statements are usually short.
    # Upgrade: per-page language detection, higher DPI for small print.
    if not (shutil.which("pdftoppm") and shutil.which("tesseract")):
        return None
    try:
        with tempfile.TemporaryDirectory() as _td:
            _src = os.path.join(_td, "in.pdf")
            with open(_src, "wb") as _fh:
                _fh.write(data)
            _pre = os.path.join(_td, "p")
            _r = subprocess.run(["pdftoppm", "-png", "-r", "200", "-f", "1", "-l", "50", _src, _pre],
                                capture_output=True, timeout=180)
            if _r.returncode != 0:
                return None
            _imgs = sorted(f for f in os.listdir(_td) if f.startswith("p-") and f.endswith(".png"))
            _pages = []
            for _img in _imgs:
                _o = subprocess.run(["tesseract", os.path.join(_td, _img), "stdout", "-l", "eng"],
                                    capture_output=True, timeout=60)
                _pages.append(_o.stdout.decode("utf-8", "replace") if _o.returncode == 0 else "")
    except Exception:
        return None
    if not _pages or len("\n".join(_pages).strip()) < 50:
        return None
    _text, _lp = _join_pages(_pages)
    return _text, total_pages or len(_pages), _lp, len(_pages)


def _extract_paged(data):
    def _pdftotext():
        proc = subprocess.run(["pdftotext", "-layout", "-", "-"], input=data, capture_output=True, timeout=60)
        if proc.returncode != 0:
            return None
        return proc.stdout.decode("utf-8", "replace")

    def _layout_pages(layout):
        _parts = layout.split("\f")
        if _parts and not _parts[-1].strip():
            _parts.pop()
        _jt, _jlp = _join_pages(_parts)
        return _jt, _jlp, len(_parts)

    def _done(text, pages, line_pages):
        if len(text.strip()) < 50 and (not pages or pages <= MAX_PAGES):
            # ponytail: OCR skipped past MAX_PAGES (issue #5) — routes rejects on the
            # true page count; no point spending up to 180s OCRing a rejected file.
            _ocr = _ocr_pdf(data, pages)
            if _ocr:
                _otext, _opages, _olp, _proc = _ocr
                return _otext, _opages, _olp, _proc
        return text, pages, line_pages, None

    # Issue #14: -layout primary — keeps label/amount pairing, 10-15x faster than pypdf on real filings.
    # Fallback: pypdf when pdftotext unavailable or yields no usable text.
    try:
        layout = _pdftotext()
    except Exception:
        layout = None
    if layout and len(layout.strip()) >= 50:
        _t, _lp, _lcount = _layout_pages(layout)
        return _done(_t, _lcount, _lp)
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "") for p in reader.pages]
    except Exception:
        if layout is None:
            raise ValueError("Could not read PDF (corrupt or unsupported?)")
        _t, _lp, _lcount = _layout_pages(layout)
        return _done(_t, _lcount, _lp)
    text, line_pages = _join_pages(pages)
    return _done(text, len(pages), line_pages)


def extract_pdf_text(data):
    text, pages, _lp, _ocr_pages = _extract_paged(data)
    return text, pages
