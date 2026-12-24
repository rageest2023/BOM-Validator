"""Orchestrator helper: Claude checks how the fixed rules classified each BOM line.

It can only change how an existing line is read. It cannot add lines, change quantities or
set a PASS, FLAG or MISSING status; those always come from checks.py.
"""

from __future__ import annotations

from pydantic import BaseModel

from ..classify import apply_quantity_basis, attributes, link_parents
from ..config import prompt
from ..llm import Claude, bom_data
from ..models import DEVICES, Bom, Category


class Correction(BaseModel):
    line_id: str
    category: Category
    speeds: list[str] | None
    ports: int | None
    support_level: str | None
    term_years: int | None
    reason: str


class Review(BaseModel):
    corrections: list[Correction]


def run(claude: Claude, bom: Bom, quantity_basis: str) -> None:
    data = bom_data(bom)
    for line, item in zip(data["lines"], bom.items, strict=True):
        line |= {"speeds": item.speeds, "ports": item.ports, "support_level": item.support_level,
                 "term_years": item.term_years}
    review = claude.ask("BOM line review", prompt("line_reviewer"), data, Review)
    by_id = {i.id: i for i in bom.items}
    relink = False
    for c in review.corrections:
        item = by_id.get(c.line_id)
        if item is None:
            continue
        before = item.category
        if c.category is not before:
            relink |= before in DEVICES or c.category in DEVICES
            item.category = c.category
            attributes(item)
        if c.speeds is not None:
            item.speeds = tuple(c.speeds)
        if c.ports is not None and c.ports > 0:
            item.ports = c.ports
        if c.support_level in ("basic", "standard", "premium"):
            item.support_level = c.support_level
        if c.term_years:
            item.term_years = c.term_years
        change = f"{before.value} to {c.category.value}" if c.category is not before else f"details of {before.value}"
        bom.notes.append(f"Claude corrected row {item.row} ({item.description[:60]}): {change}. {c.reason}")
    if relink:
        link_parents(bom)
        apply_quantity_basis(bom, quantity_basis)
