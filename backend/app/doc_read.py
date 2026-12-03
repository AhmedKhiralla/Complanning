"""Reading uploaded documents for AI imports: spreadsheets, Word, PDF (typed or scanned) and photos.

Typed content becomes plain text (tables as rows of cells separated by " | "). Scanned PDFs and photos become
PNG pages for a vision model. Nothing is stored: the file is read in memory and dropped after the request.
"""
from __future__ import annotations

import base64
import csv
import io
import re

from .api import ApiError

MAX_BYTES = 15 * 1024 * 1024
MAX_TEXT = 60_000
MAX_PAGES = 6
KINDS = {
    "xlsx": "spreadsheet", "xlsm": "spreadsheet", "csv": "csv", "txt": "text", "tsv": "csv",
    "docx": "word", "pdf": "pdf", "png": "image", "jpg": "image", "jpeg": "image", "webp": "image",
}


def kind_of(filename: str) -> str:
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    if ext not in KINDS:
        raise ApiError(422, "bad_file", "Use an Excel, CSV, Word, PDF or image file (xlsx, csv, docx, pdf, png, jpg).")
    return KINDS[ext]


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def _rows_text(rows, limit_rows: int = 400, limit_cols: int = 40) -> list[str]:
    out = []
    for r in rows:
        cells = [_cell(v) for v in list(r)[:limit_cols]]
        while cells and not cells[-1]:
            cells.pop()
        if any(cells):
            out.append(" | ".join(cells))
        if len(out) >= limit_rows:
            out.append("… (more rows not shown)")
            break
    return out


def read(filename: str, raw: bytes) -> dict:
    """{"kind", "text": str | None, "images": [png bytes], "pages": int, "sheets": [name]}."""
    if not raw:
        raise ApiError(422, "no_file", "Choose a file to read.")
    if len(raw) > MAX_BYTES:
        raise ApiError(413, "too_large", "The file is larger than 15 MB.")
    kind = kind_of(filename)
    try:
        if kind == "spreadsheet":
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            parts, names = [], []
            for ws in wb.worksheets[:8]:
                names.append(ws.title)
                rows = _rows_text(ws.iter_rows(values_only=True))
                if rows:
                    parts.append(f"## Sheet: {ws.title}\n" + "\n".join(rows))
            return {"kind": kind, "text": "\n\n".join(parts)[:MAX_TEXT], "images": [], "pages": len(names), "sheets": names}
        if kind in ("csv", "text"):
            txt = _decode(raw)
            if kind == "csv":
                dialect = csv.Sniffer().sniff(txt[:4000], delimiters=",;\t|") if txt.strip() else csv.excel
                txt = "\n".join(_rows_text(csv.reader(io.StringIO(txt), dialect)))
            return {"kind": kind, "text": txt[:MAX_TEXT], "images": [], "pages": 1, "sheets": []}
        if kind == "word":
            import docx
            d = docx.Document(io.BytesIO(raw))
            parts = [p.text.strip() for p in d.paragraphs if p.text.strip()]
            for i, t in enumerate(d.tables, start=1):
                parts.append(f"## Table {i}")
                parts += _rows_text([c.text for c in row.cells] for row in t.rows)
            return {"kind": kind, "text": "\n".join(parts)[:MAX_TEXT], "images": [], "pages": 1, "sheets": []}
        if kind == "pdf":
            return _pdf(raw)
        return {"kind": kind, "text": None, "images": [_png(raw)], "pages": 1, "sheets": []}
    except ApiError:
        raise
    except Exception:
        raise ApiError(422, "bad_file", "This file could not be read. Check that it opens on your computer, or save it again.")


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1256", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _pdf(raw: bytes) -> dict:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(raw))
    n = len(r.pages)
    texts = []
    for p in r.pages[:20]:
        try:
            texts.append(p.extract_text() or "")
        except Exception:
            texts.append("")
    text = "\n\n".join(f"## Page {i}\n{t.strip()}" for i, t in enumerate(texts, start=1) if t.strip())
    # A typed PDF has real text on its pages; a scan has none (or only a stamp), so its pages go to the vision model.
    if sum(len(t.strip()) for t in texts) >= 60 * min(n, 20):
        return {"kind": "pdf", "text": text[:MAX_TEXT], "images": [], "pages": n, "sheets": []}
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(raw)
    images = []
    for i in range(min(len(doc), MAX_PAGES)):
        img = doc[i].render(scale=2).to_pil()
        images.append(_png_from_pil(img))
    return {"kind": "scan", "text": None, "images": images, "pages": n, "sheets": []}


def _png(raw: bytes) -> bytes:
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    return _png_from_pil(img)


def _png_from_pil(img) -> bytes:
    img = img.convert("RGB")
    img.thumbnail((2000, 2000))
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()
