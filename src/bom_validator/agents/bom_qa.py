"""BOM QA: checks the visualization against the source BOM before anyone sees it.

Code checks the facts. Claude, when enabled, also reviews the wording. Code always makes
the decision from the findings, so a critical finding can never be waved through.
"""

from __future__ import annotations

import re
from collections import Counter

from pydantic import BaseModel

from ..config import prompt
from ..llm import Claude, bom_data, document_data
from ..models import DEVICES, CustomerSafeInput, Finding, QaResult
from . import bom_visualizer as viz

MAX_ROUNDS = 3
INTERNAL = re.compile(
    r"\b(supply[- ]chain|lead[- ]times?|in stock|shortages?|constrained|end[- ]of[- ](life|sale)|internal use|"
    r"non-?complian(t|ce)|validation (status|report)|discounts?|margin|list price|pricing)\b|[$€£]\s?\d",
    re.I,
)


class Review(BaseModel):
    findings: list[Finding]


def numbers(text: str) -> set[str]:
    return {f"{float(n.replace(',', '')):g}" for n in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", text)}


def known_numbers(source: CustomerSafeInput, facts: dict) -> set[str]:
    """Numbers that customer-facing text may use: those in the inputs, and BOM totals."""
    allowed = numbers(source.context)
    for document in source.supporting:
        allowed |= numbers(document.text)
    for bom in source.boms:
        allowed |= numbers(bom.filename)
        for i in bom.items:
            allowed |= numbers(f"{i.text} {i.qty:g}")
    allowed |= {f"{v:g}" for v in facts["totals"].values()}
    allowed |= {f"{n[k]:g}" for n in facts["network"] for k in ("ports", "links")}
    allowed.add(f"{sum(d['qty'] for d in facts['devices']):g}")
    allowed.add(str(len(source.boms)))
    return allowed


def check_text(text: str, where: str, allowed: set[str]) -> list[Finding]:
    found = []
    if unknown := sorted(numbers(text) - allowed):
        found.append(Finding(severity="major", location=where, problem=f"Numbers not found in the inputs: {', '.join(unknown)}.",
                             remediation="Remove these numbers or use the BOM values."))
    if m := INTERNAL.search(text):
        found.append(Finding(severity="critical", location=where, problem=f'Internal or commercial wording: "{m[0]}".',
                             remediation="Remove it. Customer-facing text must use only BOM facts and the solution context."))
    return found


def check_facts(source: CustomerSafeInput, html: str) -> list[Finding]:
    model = viz.extract(html)
    found: list[Finding] = []

    def add(severity: str, where: str, problem: str) -> None:
        found.append(Finding(severity=severity, location=where, problem=problem,
                             remediation="Regenerate the page from the source BOM."))

    if viz.render(model) != html:
        add("critical", "page", "The page differs from the approved template.")
    shown = {line["id"]: line for line in model["inventory"]}
    if len(shown) != len(model["inventory"]):
        add("critical", "inventory", "A BOM line appears more than once.")
    items = {i.id: i for b in source.boms for i in b.items}
    for i in items.values():
        line = shown.get(i.id)
        if line is None:
            add("critical", i.id, f"BOM row {i.row} is missing from the inventory.")
        elif (line["qty"], line["sku"], line["description"]) != (i.qty, i.sku, i.description):
            add("critical", i.id, f"BOM row {i.row} does not match the source.")
    if extra := set(shown) - set(items):
        add("critical", "inventory", f"Lines not in the BOM: {', '.join(sorted(extra))}.")
    devices = {d["id"]: d for d in model["devices"]}
    expected = {i.id: i for i in items.values() if i.category in DEVICES}
    placed = Counter(p["device"] for r in model["racks"] for p in r)
    if set(devices) != set(expected):
        add("critical", "devices", "The devices shown are not the devices in the BOM.")
    for key in set(devices) & set(expected):
        if devices[key]["qty"] != expected[key].qty or placed[key] != int(expected[key].qty):
            add("critical", key, "The device quantity does not match the BOM.")
    if not devices:
        found.append(Finding(severity="minor", location="devices", problem="No servers, storage or switches were recognized.",
                             remediation="Confirm that this BOM is meant to have no devices."))
    if not model["title"].strip() or not model["summary"].strip():
        add("major", "summary", "The title or summary is empty.")
    allowed = known_numbers(source, model)
    texts = [("title", model["title"]), ("subtitle", model["subtitle"]), ("summary", model["summary"])]
    texts += [(f"highlight {n}", f"{h['heading']} {h['text']}") for n, h in enumerate(model["highlights"], 1)]
    texts += [(f"role of {d['id']}", d.get("role", "")) for d in model["devices"]]
    for where, text in texts:
        found += check_text(text, where, allowed)
    return found


def decide(findings: list[Finding]) -> str:
    severities = {f.severity for f in findings}
    if severities & {"critical", "major"}:
        return "REWORK_REQUIRED"
    return "PASS_WITH_WARNINGS" if findings else "PASS"


def run(source: CustomerSafeInput, html: str, round_: int, claude: Claude | None = None) -> QaResult:
    try:
        findings = check_facts(source, html)
    except (ValueError, KeyError, TypeError) as exc:
        return QaResult(round_, "REJECTED", [Finding(severity="critical", location="page",
                        problem=f"The page data could not be read ({type(exc).__name__}).", remediation="Rebuild the page.")])
    if claude:
        review = claude.ask("BOM QA", prompt("bom_qa"), {
            "round": f"Round {round_} of {MAX_ROUNDS}",
            "solution_context": source.context,
            "boms": [bom_data(b) for b in source.boms],
            "supporting_documents": [document_data(d) for d in source.supporting],
            "page_text": viz.narrative_of(viz.extract(html)),
        }, Review)
        for f in review.findings:
            f.severity = f.severity.lower() if f.severity.lower() in ("critical", "major", "minor") else "major"
        findings += review.findings
    return QaResult(round_, decide(findings), findings)
