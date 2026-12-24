"""HTML to PPTX Converter: turns the approved page into a PowerPoint file and a PDF.

All content comes from the data inside the approved HTML. Claude writes only slide titles
and takeaways. Any that fail the BOM QA text rules are replaced with fixed wording.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt
from pydantic import BaseModel

from ..config import prompt
from ..llm import AgentError, Claude, document_data
from ..models import CustomerSafeInput
from . import bom_visualizer as viz
from .bom_qa import check_text, known_numbers

INK, MUTED, LINE, WHITE = (RGBColor.from_string(c) for c in ("1C2733", "5B6876", "D9DFE5", "FFFFFF"))
COLORS = {k: RGBColor.from_string(c) for k, c in (("server", "2F5D8A"), ("storage", "8A5A1F"), ("switch", "0B6E75"))}
ACCENT = COLORS["switch"]
RACKS_PER_SLIDE, INVENTORY_ROWS = 4, 13


class SlideText(BaseModel):
    key: str
    title: str
    takeaway: str


class DeckText(BaseModel):
    slides: list[SlideText]


def run(html: str, source: CustomerSafeInput, folder: Path, template: str = "",
        claude: Claude | None = None) -> tuple[Path, Path | None, list[str]]:
    """Return (pptx path, pdf path or None, notes)."""
    model = viz.extract(html)
    notes: list[str] = []
    text = _default_text(model)
    if claude:
        notes += _write_text(claude, model, source, text)
    pptx = folder / "customer-presentation.pptx"
    _Deck(model, text, template).build().save(str(pptx))
    pdf = to_pdf(pptx)
    if pdf is None:
        notes.append("No PDF was made because LibreOffice is not installed or failed. Open the PowerPoint file and export it as PDF.")
    return pptx, pdf, notes


def _default_text(model: dict[str, Any]) -> dict[str, tuple[str, str]]:
    text = {"overview": ("Solution at a glance", "")}
    if model["devices"]:
        text["devices"] = ("Servers, storage and switches in the solution", "")
        text["racks"] = ("Rack view", "")
    if model["network"]:
        text["network"] = ("Network connectivity by speed", "")
    if any(i["group"] in ("Services", "Software") for i in model["inventory"]):
        text["services"] = ("Software, services and support", "")
    return text


def _write_text(claude: Claude, model: dict, source: CustomerSafeInput, text: dict) -> list[str]:
    page = {k: v for k, v in model.items() if k != "racks"}
    try:
        answer = claude.ask("HTML to PPTX Converter", prompt("html_to_pptx_converter"), {
            "slides": list(text), "page": page, "solution_context": source.context,
            "supporting_documents": [document_data(d) for d in source.supporting],
        }, DeckText)
    except AgentError as exc:
        return [f"Slides use the standard titles. {exc}."]
    allowed, rejected = known_numbers(source, model), 0
    for s in answer.slides:
        if s.key not in text:
            continue
        if check_text(f"{s.title} {s.takeaway}", s.key, allowed):
            rejected += 1
        else:
            text[s.key] = (s.title, s.takeaway)
    return [f"{rejected} slides use the standard title because the written one failed the QA rules."] if rejected else []


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class _Deck:
    def __init__(self, model: dict, text: dict[str, tuple[str, str]], template: str):
        self.model, self.text = model, text
        self.deck = Presentation(template or None)
        self.branded = bool(template)
        if template:  # keep the template's masters and drop its sample slides
            ids = self.deck.slides._sldIdLst
            for slide_id in list(ids):
                self.deck.part.drop_rel(slide_id.rId)
                ids.remove(slide_id)
        else:
            self.deck.slide_width, self.deck.slide_height = Inches(13.333), Inches(7.5)
        layouts = list(self.deck.slide_layouts)
        titled = [x for x in layouts if any(p.placeholder_format.type in (1, 3) for p in x.placeholders)]
        self.layout = next((x for x in titled if x.name.lower() == "title only"), (titled or layouts)[0])
        self.scale = min(self.deck.slide_width / Inches(13.333), self.deck.slide_height / Inches(7.5))
        self.shift = 0.0
        title = next((p for p in self.layout.placeholders if p.placeholder_format.type in (1, 3)), None)
        if self.branded and title is not None and title.top is not None:
            self.shift = max(0.0, (title.top + title.height) / Inches(1) / self.scale - 1.1)

    def at(self, *inches: float) -> list[Emu]:
        """Positions are designed for a 13.33 x 7.5 inch slide and scaled to the template."""
        if len(inches) == 4:  # left, top, width, height: move down to clear a template's title
            left, top, width, height = inches
            lowest = self.deck.slide_height / Inches(1) / self.scale - height
            inches = (left, max(top, min(top + self.shift, lowest)), width, height)
        return [Emu(int(Inches(v) * self.scale)) for v in inches]

    def pt(self, size: float) -> Pt:
        return Pt(max(8, round(size * self.scale)))

    def box(self, slide, x, y, w, h, text, size=14, bold=False, color=INK, align=None):
        shape = slide.shapes.add_textbox(*self.at(x, y, w, h))
        self.write(shape.text_frame, text, size, bold, color, align)
        return shape

    def write(self, frame, text, size, bold=False, color=INK, align=None, anchor=None):
        frame.word_wrap = True
        if anchor is not None:
            frame.vertical_anchor = anchor
        for n, line in enumerate(text.split("\n")):
            p = frame.paragraphs[0] if n == 0 else frame.add_paragraph()
            p.alignment = align
            run = p.add_run()
            run.text = line
            run.font.size, run.font.bold, run.font.color.rgb = self.pt(size), bold, color
            if not self.branded:
                run.font.name = "Calibri"

    def slide(self, title: str, takeaway: str = ""):
        slide = self.deck.slides.add_slide(self.layout)
        for p in list(slide.placeholders):
            if slide.shapes.title is None or p.shape_id != slide.shapes.title.shape_id:
                p._element.getparent().remove(p._element)
        if self.branded and slide.shapes.title is not None:
            slide.shapes.title.text = title
        elif slide.shapes.title is not None:
            heading = slide.shapes.title
            heading.left, heading.top, heading.width, heading.height = self.at(0.6, 0.4, 12.1, 0.75)
            self.write(heading.text_frame, title, 28, True, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.MIDDLE)
        else:
            self.box(slide, 0.6, 0.4, 12.1, 0.75, title, 28, True)
        if takeaway:
            self.box(slide, 0.6, 1.15, 12.1, 0.5, takeaway, 16, color=MUTED)
        return slide

    def table(self, slide, headers, rows, widths, top=1.4, size=13, row_height=0.38):
        shape = slide.shapes.add_table(len(rows) + 1, len(headers), *self.at(0.6, top, sum(widths), row_height * (len(rows) + 1)))
        table = shape.table
        for c, width in enumerate(widths):
            table.columns[c].width = self.at(width)[0]
        for r, row in enumerate([headers, *rows]):
            table.rows[r].height = self.at(row_height)[0]
            for c, value in enumerate(row):
                cell = table.cell(r, c)
                cell.fill.solid()
                cell.fill.fore_color.rgb = INK if r == 0 else WHITE if r % 2 else RGBColor(0xF4, 0xF6, 0xF8)
                cell.margin_top = cell.margin_bottom = self.at(0.04)[0]
                right = headers[c] in ("Quantity", "Adapter ports", "Cables and transceivers")
                self.write(cell.text_frame, str(value), size, r == 0, WHITE if r == 0 else INK,
                           PP_ALIGN.RIGHT if right else None, MSO_ANCHOR.MIDDLE)

    def pages(self, title, takeaway, headers, rows, widths, per_page, **style):
        for start in range(0, len(rows), per_page):
            part = rows[start : start + per_page]
            suffix = f" ({start // per_page + 1} of {-(-len(rows) // per_page)})" if len(rows) > per_page else ""
            shown = takeaway if not start else ""
            place = {"top": 1.85, **style} if shown else style
            self.table(self.slide(title + suffix, shown), headers, part, widths, **place)

    def build(self):
        m, text = self.model, self.text
        cover = self.slide(m["title"])
        if not self.branded and cover.shapes.title is not None:
            t = cover.shapes.title
            t.left, t.top, t.width, t.height = self.at(0.9, 2.4, 11.5, 1.3)
            t.text_frame.paragraphs[0].runs[0].font.size = self.pt(40)
            bar = cover.shapes.add_shape(MSO_SHAPE.RECTANGLE, *self.at(0, 0, 0.35, 7.5))
            bar.fill.solid()
            bar.fill.fore_color.rgb = ACCENT
            bar.line.fill.background()
            bar.shadow.inherit = False
        if m["subtitle"]:
            self.box(cover, 0.9, 3.75, 11.5, 0.8, m["subtitle"], 20, color=MUTED)

        slide = self.slide(*text["overview"])
        self.box(slide, 0.6, 1.8, 12.1, 1.3, m["summary"], 18)
        for n, (label, value) in enumerate(list(m["totals"].items())[:6]):
            self.box(slide, 0.6 + n * 2.05, 3.2, 1.95, 0.75, f"{value:g}", 36, True, ACCENT)
            self.box(slide, 0.6 + n * 2.05, 3.95, 1.95, 0.4, label, 14, color=MUTED)
        width = 12.1 / max(1, len(m["highlights"][:4]))
        for n, h in enumerate(m["highlights"][:4]):
            self.box(slide, 0.6 + n * width, 4.8, width - 0.2, 0.4, h["heading"], 16, True)
            self.box(slide, 0.6 + n * width, 5.2, width - 0.2, 1.7, h["text"], 14)

        if "devices" in text:
            rows = [[_clip(d["name"], 75), d["vendor"], d["kind"].capitalize(), _clip(d.get("role") or "", 45), f"{d['qty']:g}"] for d in m["devices"]]
            columns = [("Device", 5.2), ("Vendor", 1.9), ("Type", 1.2), ("Role", 2.7), ("Quantity", 1.1)]
            used = [n for n, (name, _) in enumerate(columns) if name not in ("Vendor", "Role") or any(r[n] for r in rows)]
            rows = [[r[n] for n in used] for r in rows]
            headers, widths = [columns[n][0] for n in used], [columns[n][1] for n in used]
            widths[0] += 12.1 - sum(widths)
            self.pages(*text["devices"], headers, rows, widths, 11)
            for start in range(0, len(m["racks"]), RACKS_PER_SLIDE):
                self.racks(start)
        if "network" in text:
            self.pages(*text["network"], ["Speed", "Adapter ports", "Cables and transceivers"],
                       [[n["speed"], f"{n['ports']:g}", f"{n['links']:g}"] for n in m["network"]], [3.0, 2.2, 3.2], 11)
        if "services" in text:
            rows = [[_clip(i["description"], 95), i["group"], f"{i['qty']:g}"] for i in m["inventory"] if i["group"] in ("Services", "Software")]
            self.pages(*text["services"], ["Item", "Type", "Quantity"], rows, [9.0, 1.7, 1.4], 11)
        rows = [[_clip(i["sku"], 24), _clip(i["description"], 105), i["group"], f"{i['qty']:g}"] for i in m["inventory"]]
        self.pages("Appendix: bill of materials", "", ["Part number", "Description", "Type", "Quantity"], rows,
                   [2.3, 7.4, 1.3, 1.1], INVENTORY_ROWS, top=1.3, size=11, row_height=0.38)
        return self.deck

    def racks(self, start: int) -> None:
        names = {d["id"]: d for d in self.model["devices"]}
        title, takeaway = self.text["racks"]
        total = len(self.model["racks"])
        part = self.model["racks"][start : start + RACKS_PER_SLIDE]
        if total > RACKS_PER_SLIDE:
            title += f" (racks {start + 1} to {start + len(part)} of {total})"
        slide = self.slide(title, takeaway if not start else "")
        top, unit = 2.05, 4.6 / viz.RACK_UNITS
        for n, rack in enumerate(part):
            x = 0.6 + n * 2.35
            self.box(slide, x, 1.68, 2.0, 0.32, f"Rack {start + n + 1}", 12, True, align=PP_ALIGN.CENTER)
            frame = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *self.at(x, top, 2.0, 4.6))
            frame.fill.solid()
            frame.fill.fore_color.rgb = RGBColor(0xE9, 0xED, 0xF0)
            frame.line.color.rgb = INK
            frame.shadow.inherit = False
            for p in rack:
                y = top + (viz.RACK_UNITS - p["bottom"] - p["units"] + 1) * unit
                box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *self.at(x + 0.08, y, 1.84, p["units"] * unit))
                box.name = _clip(names[p["device"]]["name"], 60)
                box.fill.solid()
                box.fill.fore_color.rgb = COLORS[names[p["device"]]["kind"]]
                box.line.color.rgb = WHITE
                box.line.width = Pt(0.5)
                box.shadow.inherit = False
        # Beside the racks: the devices by name when there is room, otherwise the color key.
        x, shown = 0.6 + len(part) * 2.35 + 0.2, list(dict.fromkeys(p["device"] for r in part for p in r))
        if len(part) <= 2 and len(shown) <= 9:
            key = [(names[d]["kind"], f"{names[d]['qty']:g} x {_clip(names[d]['name'], 60)}") for d in shown]
        else:
            key = [(k, k.capitalize()) for k in dict.fromkeys(names[d]["kind"] for d in shown)]
        for n, (kind, label) in enumerate(key):
            y = top + n * 0.5
            chip = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *self.at(x, y + 0.09, 0.2, 0.2))
            chip.fill.solid()
            chip.fill.fore_color.rgb = COLORS[kind]
            chip.line.fill.background()
            chip.shadow.inherit = False
            self.box(slide, x + 0.3, y, 12.3 - x, 0.4, label, 14)
        self.box(slide, 0.6, 6.8, 12.1, 0.4, "Rack positions are illustrative. Heights not stated in the bill of materials are drawn as 1U for switches and 2U for other devices.", 11, color=MUTED)


def to_pdf(pptx: Path) -> Path | None:
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        return None
    with tempfile.TemporaryDirectory() as profile:  # a private profile avoids clashes with an open LibreOffice
        try:
            subprocess.run([office, f"-env:UserInstallation={Path(profile).as_uri()}", "--headless", "--convert-to", "pdf",
                            "--outdir", str(pptx.parent), str(pptx)], check=True, capture_output=True, timeout=300)
        except (subprocess.SubprocessError, OSError):
            return None
    pdf = pptx.with_suffix(".pdf")
    return pdf if pdf.exists() else None
