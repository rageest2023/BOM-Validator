"""Read BOM files (Excel, CSV) and documents (PDF, Word, Excel, CSV, text)."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import docx
import openpyxl
import pypdf

from .models import Bom, Document, LineItem


class UnreadableFile(Exception):
    """The file is missing, corrupted, password-protected or has no usable content."""


# Header names seen in vendor exports, best match first. Used as hints only: if no header
# row is found, columns are identified by their content.
HEADERS = {
    "qty": (
        r"(ext(ended)?|total|order)\.? (qty|quantity)",
        r"(qty|quantity)",
        r"(qty|quantity) .*",
        r".* (qty|quantity)",
    ),
    "sku": (
        r"(sku|part|product|material|mfg part|manufacturer part|option|item)[ -]?(number|no\.?|num|#|id|code)s?",
        r"skus?|mpn|p/n|part|product id",
        r"(product|part|item)",
    ),
    "description": (
        r"(product |item |part |line )?(description|desc\.?)",
        r"(product |item )?name",
        r"(product|item|component|option|configuration)",
    ),
    "months": (r"(service )?(duration|term) ?\(?months?\)?",),
}
UNIT_QTY = re.compile(r"unit (qty|quantity)|(qty|quantity) (per|/) ?(unit|system|server)", re.I)
SKU_LIKE = re.compile(r"^(?=.*\d)[A-Z0-9][A-Z0-9#./_+ -]{2,39}$", re.I)


def _rows(path: Path) -> list[tuple[str, list[list[str]]]]:
    """Return [(sheet name, rows of text cells)]."""
    suffix = path.suffix.lower()
    try:
        if suffix in (".xlsx", ".xlsm"):
            book = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                return [
                    (ws.title, [[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)])
                    for ws in book.worksheets
                    if ws.sheet_state == "visible"
                ]
            finally:
                book.close()
        if suffix in (".csv", ".tsv", ".txt"):
            text = _decode(path.read_bytes())
            try:
                dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
            except csv.Error:
                dialect = csv.excel_tab if suffix == ".tsv" else csv.excel
            return [("CSV", [[c.strip() for c in row] for row in csv.reader(io.StringIO(text), dialect)])]
    except UnreadableFile:
        raise
    except Exception as exc:  # openpyxl raises many types for damaged or encrypted files
        raise UnreadableFile(f"{path.name} could not be opened ({type(exc).__name__})") from exc
    if suffix == ".xls":
        raise UnreadableFile(f"{path.name} is in the old .xls format. Save it as .xlsx and upload it again")
    raise UnreadableFile(f"{path.name} is not an Excel or CSV file")


def _decode(raw: bytes) -> str:
    if b"\x00" in raw[:4096] and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise UnreadableFile("the file is binary, not text")
    for encoding in ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"\s+", " ", str(value)).strip()


def _number(text: str) -> float | None:
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.0+)?", text):
        text = text.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return None
    return value if 0 <= value < 1e6 else None


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    best: tuple[int, dict[str, int]] | None = None
    for index, row in enumerate(rows[:60]):
        columns: dict[str, int] = {}
        for kind in HEADERS:
            for pattern in HEADERS[kind]:
                hit = next(
                    (
                        c
                        for c, cell in enumerate(row)
                        if c not in columns.values() and re.fullmatch(pattern, cell.strip(" *:"), re.I)
                    ),
                    None,
                )
                if hit is not None:
                    columns[kind] = hit
                    break
        if "description" in columns and "qty" in columns and (best is None or len(columns) > len(best[1])):
            best = (index, columns)
    return best


def _columns_by_content(rows: list[list[str]]) -> dict[str, int] | None:
    width = max((len(r) for r in rows), default=0)
    columns: dict[str, int] = {}
    lengths, counts, skus = [], [], []
    for c in range(width):
        cells = [r[c] for r in rows if c < len(r) and r[c]]
        if not cells:
            continue
        words = [x for x in cells if re.search(r"[A-Za-z]{3}", x)]
        lengths.append((sum(map(len, words)) / len(cells), c))
        whole = [n for x in cells if (n := _number(x)) is not None and n.is_integer() and n < 10000]
        counts.append((len(whole) / len(cells), len(whole), c))
        skus.append((sum(bool(SKU_LIKE.match(x)) and _number(x) is None for x in cells) / len(cells), c))
    if not lengths:
        return None
    columns["description"] = max(lengths)[1]
    # A running line number (1, 2, 3 ...) also looks like a quantity, so skip those columns.
    for ratio, n, c in sorted(counts, reverse=True):
        values = [int(_number(r[c])) for r in rows if c < len(r) and _number(r[c]) is not None]
        running = n > 2 and all(b - a == 1 for a, b in zip(values, values[1:], strict=False))
        if ratio > 0.7 and not running and c != columns["description"]:
            columns["qty"] = c
            break
    ranked = [(s, c) for s, c in skus if c not in columns.values() and s > 0.5]
    if ranked:
        columns["sku"] = max(ranked)[1]
    return columns if "qty" in columns else None


def read_bom(path: str | Path, index: int, filename: str | None = None) -> Bom:
    path = Path(path)
    filename = filename or path.name
    bom = Bom(index, filename, [])
    for sheet, rows in _rows(path):
        header = _find_header(rows)
        if header:
            start, columns = header
            names = rows[start]
            if UNIT_QTY.search(names[columns["qty"]]):
                bom.notes.append(
                    f'Sheet "{sheet}": the quantity column is "{names[columns["qty"]]}", which may be per system. '
                    "Check the quantity basis setting."
                )
        else:
            columns = _columns_by_content(rows)
            start = -1
            if columns is None:
                if any(any(r) for r in rows):
                    bom.notes.append(f'Sheet "{sheet}": no line items recognized, so it was not checked.')
                continue
            bom.notes.append(f'Sheet "{sheet}": no header row found. Columns were identified by content.')
        blank_qty = 0
        for offset, row in enumerate(rows[start + 1 :], start=start + 2):

            def cell(kind: str, row=row, columns=columns) -> str:
                c = columns.get(kind)
                return row[c] if c is not None and c < len(row) else ""

            description, sku, listed = cell("description"), cell("sku"), _number(cell("qty"))
            if not (description or sku) or re.match(r"(sub|grand)?\s*-?total\b", description or sku, re.I):
                continue
            if listed is None:
                # A line with neither a SKU nor a quantity is a section heading or a footnote.
                if not sku or not description or cell("qty"):
                    continue
                blank_qty += 1
            bom.items.append(
                LineItem(
                    id=f"B{index}-L{len(bom.items) + 1}",
                    sheet=sheet,
                    row=offset,
                    sku=sku,
                    description=description or sku,
                    listed_qty=listed,
                    qty=1 if listed is None else listed,
                    term_months=int(_number(cell("months")) or 0) or None,
                )
            )
        if blank_qty:
            bom.notes.append(f'Sheet "{sheet}": {blank_qty} lines have no quantity and were counted as 1.')
    if not bom.items:
        raise UnreadableFile(f"{filename} has no recognizable line items (a description and a quantity)")
    return bom


def read_document(path: str | Path, filename: str | None = None) -> Document:
    path = Path(path)
    filename = filename or path.name
    suffix = path.suffix.lower()
    sections: list[tuple[str, str]] = []
    try:
        if suffix == ".pdf":
            reader = pypdf.PdfReader(path)
            if reader.is_encrypted and not reader.decrypt(""):
                raise UnreadableFile(f"{filename} is password-protected")
            sections = [(f"page {n}", p.extract_text() or "") for n, p in enumerate(reader.pages, 1)]
        elif suffix == ".docx":
            sections = _docx_sections(path)
        elif suffix in (".md", ".txt"):
            sections = [
                (f"line {n}", line) for n, line in enumerate(_decode(path.read_bytes()).splitlines(), 1)
            ]
        else:
            for sheet, rows in _rows(path):
                sections += [
                    (f"{sheet} row {n}", " | ".join(c for c in row if c)) for n, row in enumerate(rows, 1)
                ]
    except UnreadableFile:
        raise
    except Exception as exc:
        raise UnreadableFile(f"{filename} could not be opened ({type(exc).__name__})") from exc
    sections = [(where, text.strip()) for where, text in sections if text.strip()]
    if not sections:
        raise UnreadableFile(f"{filename} has no readable text. A scanned PDF needs text recognition first")
    return Document(filename, sections)


def _docx_sections(path: Path) -> list[tuple[str, str]]:
    document = docx.Document(str(path))
    sections, heading, paragraph, table = [], "", 0, 0
    for block in document.iter_inner_content():
        if isinstance(block, docx.table.Table):
            table += 1
            for n, row in enumerate(block.rows, 1):
                cells = list(dict.fromkeys(_cell(c.text) for c in row.cells if c.text.strip()))
                sections.append((f"table {table} row {n}", " | ".join(cells)))
            continue
        paragraph += 1
        if (block.style.name or "").startswith("Heading"):
            heading = block.text.strip()
        where = f"paragraph {paragraph}" + (f", {heading}" if heading else "")
        sections.append((where, block.text))
    return sections
