"""Assemble the internal report in the order the guidelines set."""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING

from .agents.supply_chain_risk_advisor import DISCLAIMER
from .models import Status

if TYPE_CHECKING:
    from .orchestrator import Result

Block = tuple  # ("h1" | "h2" | "h3" | "p", text), ("ul", [text]) or ("table", headers, rows)


def build(r: Result) -> list[Block]:
    out: list[Block] = [("h1", "BOM Validation Report")]
    counts = {s: sum(c.status is s for cs in r.checks.values() for c in cs) for s in Status}
    out.append(("p", f"{counts[Status.MISSING]} missing and {counts[Status.FLAG]} flagged across {len(r.boms)} "
                     f"BOM{'s' if len(r.boms) > 1 else ''}. This report is internal. Do not send it to the customer."))
    out.append(("p", f"The fixed rules did the checks. The language model for this run was {r.llm_name}." if r.llm_name
                else "This run used only the fixed rules, not a language model."))
    if r.markings:
        out += [("h2", "Restrictive markings found"), ("ul", r.markings),
                ("p", "Check that you may share information from these files before you send any customer file from this run.")]
    if r.notes:
        out += [("h2", "Notes on this run"), ("ul", r.notes)]
    for bom in r.boms:
        results = r.checks[bom.index]
        out += [("h2", bom.label), ("h3", "Issues summary")]
        for status, title in ((Status.MISSING, "MISSING (Critical): add before quoting"),
                              (Status.FLAG, "FLAG (Advisory): review or confirm with the customer")):
            rows = [[c.category, f"{c.item}. {c.details}", c.action] for c in results if c.status is status]
            if rows:
                out += [("p", title), ("table", ["Category", "Gap", "Recommended action"], rows)]
        if all(c.status is Status.PASS for c in results):
            out.append(("p", "No issues found."))
        out += [("h3", "Full validation checklist"),
                ("table", ["Category", "Check item", "Status", "Details"], [[c.category, c.item, c.status.value, c.details] for c in results])]
        if bom.notes:
            out += [("h3", "Assumptions and corrections"), ("ul", bom.notes)]
    if r.cross:
        out += [("h2", "Cross-BOM Summary"), ("table", ["Topic", "Finding"], [list(x) for x in r.cross])]
    out += _supply(r)
    if r.requirements:
        out += _requirements(r)
    out += _deliverables(r)
    return out


def _supply(r: Result) -> list[Block]:
    a = r.supply
    out = [("h2", "Supply Chain Availability and Replacement Advisory — Internal Use Only"),
           ("p", f"Status: {a.state.upper()}. {a.assessed} of {a.total} BOM lines assessed against accepted sources for {a.region or 'no region'}.")]
    if a.findings:
        rows = [[f"{f.sku} ({f.description[:60]})", f.status, f.replacement or "None stated", f"{f.publication}, {f.published} {f.link}".strip(), f.note]
                for f in a.findings]
        out.append(("table", ["Item", "Status in source", "Replacement in source", "Source", "Note"], rows))
    if a.gaps:
        out += [("p", "Coverage and unknowns:"), ("ul", a.gaps)]
    return [*out, ("p", DISCLAIMER)]


def _requirements(r: Result) -> list[Block]:
    q = r.requirements
    tally: dict[str, int] = {}
    for x in q.results:
        tally[x.status] = tally.get(x.status, 0) + 1
    out = [("h2", f"BOM-to-{r.term} Compliance Report"),
           ("p", f"{q.filename}: {len(q.results)} requirements. " + ", ".join(f"{n} {s}" for s, n in tally.items()) + ("." if tally else ""))]
    if q.notes:
        out.append(("ul", q.notes))
    if q.results:
        out.append(("table", ["ID", "Requirement", "Status", "BOM lines", "Explanation", "Action"],
                    [[x.id, f"{x.requirement} ({x.location})", x.status, "; ".join(x.evidence) or "None", x.explanation, x.action] for x in q.results]))
    return out


def _deliverables(r: Result) -> list[Block]:
    if not (r.html or r.presentation_note):
        return []
    out: list[Block] = [("h2", "Customer files")]
    if r.html:
        last = r.qa[-1]
        if last.approved:
            out.append(("p", f"Interactive visualization: {r.html.relative_to(r.folder)}. BOM QA decision: {last.decision} in round {last.round}."))
        else:
            out.append(("p", f"Draft — did not pass QA after {last.round} round{'s' if last.round > 1 else ''}: {r.html.relative_to(r.folder)}."))
        if last.findings:
            out.append(("table", ["Severity", "Where", "Finding", "Fix"], [[f.severity, f.location, f.problem, f.remediation] for f in last.findings]))
    files = [str(p.relative_to(r.folder)) for p in (r.pptx, r.pdf) if p]
    if files:
        out.append(("p", f"Customer presentation: {' and '.join(files)}."))
    if r.presentation_note:
        out.append(("p", r.presentation_note))
    return out


def _md(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"([\\`*_|<>\[\]])", r"\\\1", text)).strip()


def to_markdown(blocks: list[Block]) -> str:
    out = []
    for kind, *rest in blocks:
        if kind == "table":
            headers, rows = rest
            out.append("\n".join(["| " + " | ".join(map(_md, headers)) + " |", "|" + " --- |" * len(headers),
                                  *("| " + " | ".join(map(_md, row)) + " |" for row in rows)]))
        elif kind == "ul":
            out.append("\n".join(f"- {_md(x)}" for x in rest[0]))
        else:
            out.append({"h1": "# ", "h2": "## ", "h3": "### ", "p": ""}[kind] + _md(rest[0]))
    return "\n\n".join(out) + "\n"


STYLE = """body{font:15px/1.5 system-ui,"Segoe UI",Arial,sans-serif;color:#1c2733;max-width:1100px;margin:32px auto;padding:0 20px}
h1{font-size:28px}h2{font-size:20px;margin-top:40px;border-top:1px solid #d9dfe5;padding-top:20px}h3{font-size:16px;margin-top:24px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px;margin:8px 0 20px}
th,td{text-align:left;vertical-align:top;padding:8px 10px;border-bottom:1px solid #d9dfe5;overflow-wrap:break-word}th{background:#f4f6f8}
.MISSING,.NON-COMPLIANT{color:#a11d1d;font-weight:600}.FLAG,.PARTIAL{color:#855300;font-weight:600}.PASS,.COMPLIANT{color:#1c6b3a;font-weight:600}"""


def to_html(blocks: list[Block]) -> str:
    esc, out = html.escape, []
    for kind, *rest in blocks:
        if kind == "table":
            headers, rows = rest
            styled = {"MISSING", "FLAG", "PASS", "COMPLIANT", "PARTIAL", "NON-COMPLIANT"}
            body = "".join("<tr>" + "".join(f'<td class="{c}">{c}</td>' if c in styled else f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in rows)
            out.append(f'<div class="scroll"><table><thead><tr>{"".join(f"<th>{esc(h)}</th>" for h in headers)}</tr></thead><tbody>{body}</tbody></table></div>')
        elif kind == "ul":
            out.append("<ul>" + "".join(f"<li>{esc(x)}</li>" for x in rest[0]) + "</ul>")
        else:
            out.append(f"<{kind}>{esc(rest[0])}</{kind}>")
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>BOM Validation Report</title><style>{STYLE}</style></head><body>{''.join(out)}</body></html>")
