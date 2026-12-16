"""Turn each RFQ format into plain text, and load the reference CSVs.

One function per input format. Every RFQ loader returns a plain string.
Never reads answer_key/.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Callable

from .schema import CrossReference, Customer, Product


def load_txt(path: Path) -> str:
    """Email / forwarded chain / messy text: the file as it is."""
    return Path(path).read_text(encoding="utf-8")


def load_pdf(path: Path) -> str:
    """PDF: the text of every page, pages separated by a blank line."""
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        pages = [page.extract_text() or "" for page in pdf.pages]
    return "\n\n".join(p.strip() for p in pages if p.strip())


def load_xlsx(path: Path) -> str:
    """Excel: one line per non-empty row, cells joined by tabs; one block per sheet."""
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    blocks = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(c.strip() for c in cells):
                rows.append("\t".join(cells).rstrip("\t"))
        if rows:
            blocks.append(f"## Sheet: {ws.title}\n" + "\n".join(rows))
    wb.close()
    return "\n\n".join(blocks)


def load_image(path: Path) -> str:
    """Photo: no OCR yet, so there is no text. Callers should emit RFQOutput.stub()."""
    return ""


LOADERS: dict[str, Callable[[Path], str]] = {
    ".txt": load_txt,
    ".pdf": load_pdf,
    ".xlsx": load_xlsx,
    ".png": load_image,
    ".jpg": load_image,
    ".jpeg": load_image,
}


def load_rfq(path: Path) -> str:
    """Plain text of any RFQ file, chosen by extension."""
    path = Path(path)
    try:
        loader = LOADERS[path.suffix.lower()]
    except KeyError:
        raise ValueError(f"unsupported RFQ format: {path.suffix}") from None
    return loader(path)


# --------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def load_products(path: Path) -> list[Product]:
    return [Product(**row) for row in _read_csv(path)]


def load_customers(path: Path) -> list[Customer]:
    return [Customer(**row) for row in _read_csv(path)]


def load_cross_reference(path: Path) -> list[CrossReference]:
    return [CrossReference(**row) for row in _read_csv(path)]
