"""Read BOM files (Excel, CSV) and documents (PDF, Word, Excel, CSV, text)."""

from __future__ import annotations

import csv
import importlib
import io
import re
from pathlib import Path
from types import ModuleType

import docx
import openpyxl

from .models import Bom, Document, LineItem


class UnreadableFile(Exception):
    """The file is missing, corrupted, password-protected or has no usable content."""


# Header names seen in vendor exports, best match first. When several columns match, the one
# that is filled in most often on lines with a quantity wins.
HEADERS = {
    "qty": (
        r"(ext(ended)?|total|order)\.? (qty|quantity)",
        r"(qty|quantity)",
        r"(qty|quantity) .*",
        r".* (qty|quantity)",
    ),
    "description": (
        r"(product |item |part |line |option )?(description|desc\.?)",
        r"(option|item|component|product|part) name|name",
        r"(product|item|component|option|configuration)",
    ),
    "sku": (
        r"skus?|mpn|p/n|part|(sku|part|product|material|mfg part|manufacturer part)[ -]?(number|no\.?|num|#|id|code)s?",
        r"(option|item)[ -]?(number|no\.?|num|#|id|code)s?",
        r"(product|part|item)",
    ),
}
# Optional columns. "system" columns name a configured product and how many of it are ordered;
# the lines below it then list quantities for one product.
OPTIONAL = {
    "system": r"(product|system|solution|config(uration)?|bundle) name",
    "system_qty": r"(product|system|solution|config(uration)?|bundle) (qty|quantity)",
    "module": r"module( name)?|option (class|type|category)|category",
    "line": r"line( ?(number|no\.?|#|item))?|item no\.?",
    "months": r"(service )?(duration|term) ?\(?(months?)?\)?",
}
UNIT_QTY = re.compile(r"unit (qty|quantity)|(qty|quantity) (per|/) ?(unit|system|server)", re.I)
SKU_LIKE = re.compile(r"^(?=.*\d)[A-Z0-9][A-Z0-9#./_+ -]{2,39}$", re.I)
NUMBERED = re.compile(r"\d+(\.\d+)+")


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
        if suffix == ".pdf":
            return [("PDF", _pdf_rows(path))]
    except UnreadableFile:
        raise
    except Exception as exc:  # openpyxl raises many types for damaged or encrypted files
        raise UnreadableFile(f"{path.name} could not be opened ({type(exc).__name__})") from exc
    if suffix == ".xls":
        raise UnreadableFile(f"{path.name} is in the old .xls format. Save it as .xlsx and upload it again")
    raise UnreadableFile(f"{path.name} is not an Excel, CSV or PDF file")


def _pdf_library(name: str, path: Path) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        raise UnreadableFile(f"{path.name} is a PDF, and the Python package {name} is not installed here. "
                             "Copy its table to an Excel or CSV file") from exc


def _pdf_rows(path: Path) -> list[list[str]]:
    """Rebuild the line-item table of a PDF quote from the position of each word."""
    out: list[list[str]] = []
    columns: list[tuple[float, float, str]] = []  # left edge, right edge, heading
    pdfplumber = _pdf_library("pdfplumber", path)
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            lines: list[list[dict]] = []
            for word in sorted(page.extract_words(), key=lambda w: (w["top"], w["x0"])):
                if lines and abs(word["top"] - lines[-1][0]["top"]) < 2.5:
                    lines[-1].append(word)
                else:
                    lines.append([word])
            in_table, heading, first = False, None, False
            for line in lines:
                cells = _pdf_cells(line)
                texts = [t for *_, t in cells]
                if _match_headers(texts):
                    first = not columns
                    if first:
                        out.append(texts)
                    columns, in_table, heading = cells, True, line
                    continue
                if not in_table:
                    if not columns:
                        out.append([" ".join(texts)])
                    continue
                if heading and line[0]["top"] - heading[0]["top"] < 1.3 * (heading[0]["bottom"] - heading[0]["top"]):
                    # The heading wraps, such as "Service / Duration / (Months)".
                    for w in line:
                        n = _pdf_column(w["x0"], w["x1"], columns)
                        columns[n] = (*columns[n][:2], f"{columns[n][2]} {w['text']}")
                    if first:
                        out[-1] = [h for *_, h in columns]
                    heading = line
                    continue
                heading = None
                row = [""] * len(columns)
                for left, right, text in cells:
                    n = _pdf_column(left, right, columns)
                    row[n] = f"{row[n]} {text}".strip()
                qty = next(n for n, (*_, h) in enumerate(columns) if re.fullmatch(HEADERS["qty"][1], h, re.I)
                           or re.search(r"\b(qty|quantity)\b", h, re.I))
                if row[qty] or len(out) < 2:
                    out.append(row)
                elif _number(out[-1][qty] if qty < len(out[-1]) else "") is not None:
                    _pdf_wrap(out[-1], row, columns)
    if not columns:
        raise UnreadableFile(f"{path.name} has no table with a description and a quantity column")
    return out


def _pdf_cells(words: list[dict]) -> list[tuple[float, float, str]]:
    """Join the words of one line into cells. A gap wider than about one letter starts a new cell."""
    cells: list[list] = []
    for w in sorted(words, key=lambda w: w["x0"]):
        if cells and w["x0"] - cells[-1][1] < 0.9 * (w["bottom"] - w["top"]):
            cells[-1][1], cells[-1][2] = w["x1"], f"{cells[-1][2]} {w['text']}"
        else:
            cells.append([w["x0"], w["x1"], w["text"]])
    return [tuple(c) for c in cells]


def _pdf_column(left: float, right: float, columns: list[tuple[float, float, str]]) -> int:
    overlap = [min(right, r) - max(left, x) for x, r, _ in columns]
    return max(range(len(columns)), key=overlap.__getitem__)


def _pdf_wrap(previous: list[str], row: list[str], columns: list[tuple[float, float, str]]) -> None:
    """Add a wrapped second line to the row above it."""
    kinds = _match_headers([h for *_, h in columns]) or {}
    sku, description = kinds.get("sku", [None])[0], kinds.get("description", [None])[0]
    if description is not None and row[description] and not any(t for n, t in enumerate(row) if n not in (sku, description)):
        previous[description] = f"{previous[description]} {row[description]}".strip()
    # A part number continues only after a hyphen. Other text there is a remark such as "TAA".
    if sku is not None and row[sku] and previous[sku].endswith("-"):
        previous[sku] += row[sku]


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


def _match_headers(row: list[str]) -> dict[str, list[int]] | None:
    """Return the columns that could hold each kind of value, best first, or None if this
    row is not a header."""
    found: dict[str, list[int]] = {}
    cells = [c.strip(" *:") for c in row]
    for kind, patterns in HEADERS.items():
        hits = [c for p in patterns for c, cell in enumerate(cells) if re.fullmatch(p, cell, re.I)]
        found[kind] = list(dict.fromkeys(hits))
    return found if found["description"] and found["qty"] else None


def _find_header(rows: list[list[str]]) -> tuple[int, dict[str, int]] | None:
    candidates = [(n, m) for n, row in enumerate(rows[:80]) if (m := _match_headers(row))]
    if not candidates:
        return None
    start, found = max(candidates, key=lambda x: (sum(map(bool, x[1].values())), -x[0]))
    cells = [c.strip(" *:") for c in rows[start]]
    optional = {
        kind: next((c for c, cell in enumerate(cells) if re.fullmatch(p, cell, re.I)), None)
        for kind, p in OPTIONAL.items()
    }
    body = rows[start + 1 :]

    def filled(c: int, among: list[list[str]] = body) -> int:
        return sum(c < len(r) and bool(r[c]) for r in among)

    columns: dict[str, int] = {}
    for kind in ("qty", "description", "sku"):
        options = [c for c in found[kind] if c not in columns.values()]
        rows_used = body if kind == "qty" else [r for r in body if columns["qty"] < len(r) and r[columns["qty"]]]
        most = max((filled(c, rows_used) for c in options), default=0)
        good = [c for c in options if filled(c, rows_used) >= 0.6 * most]
        if good:
            columns[kind] = good[0]
    if "description" not in columns:
        return None
    for kind, c in optional.items():
        if c is not None and c not in columns.values():
            columns[kind] = c
    if not {"system", "system_qty"} <= set(columns):
        columns.pop("system", None)
        columns.pop("system_qty", None)
    return start, columns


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
        bom.preamble += "\n".join(" ".join(c for c in r if c) for r in rows[: max(start, 0)])
        blank_qty, section, systems = 0, "", 1.0
        for offset, row in enumerate(rows[start + 1 :], start=start + 2):

            def cell(kind: str, row=row, columns=columns) -> str:
                c = columns.get(kind)
                return row[c] if c is not None and c < len(row) else ""

            description, sku, listed = cell("description"), cell("sku"), _number(cell("qty"))
            if cell("system") and not description and (count := _number(cell("system_qty"))) is not None:
                section, systems = f"{offset} {cell('system')}", count
                continue
            if not (description or sku) or re.match(r"(sub|grand)?\s*-?total\b", description or sku, re.I):
                continue
            if listed is None:
                # A line with neither a SKU nor a quantity is a section heading or a footnote.
                if not sku or not description or cell("qty"):
                    continue
                blank_qty += 1
            number = cell("line")
            if NUMBERED.fullmatch(number):  # 2.0, 2.1 and 2.1.3 all belong to product 2
                section = number.split(".")[0]
            bom.items.append(
                LineItem(
                    id=f"B{index}-L{len(bom.items) + 1}",
                    sheet=sheet,
                    ref=f"line {number}" if NUMBERED.fullmatch(number) else f"row {offset}",
                    sku=sku,
                    description=description or sku,
                    listed_qty=listed,
                    qty=1 if listed is None else listed,
                    section=section,
                    systems=systems,
                    module=cell("module"),
                    term_months=int(_number(cell("months")) or 0) or None,
                )
            )
        if any(i.sheet == sheet and i.systems != 1 for i in bom.items):
            bom.notes.append(
                f'Sheet "{sheet}": lines list quantities for one product, so they were multiplied by the product quantity.'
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
            reader = _pdf_library("pypdf", path).PdfReader(path)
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
