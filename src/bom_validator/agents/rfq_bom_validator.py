"""RFQ BOM Validator: compares all BOMs, as one solution, with the customer's requirements.

Claude finds and assesses the requirements. Code then confirms that each requirement is
quoted from the file and that each piece of evidence is a real BOM line. Without Claude,
the agent lists the requirements and candidate BOM lines and leaves every status open.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel

from ..config import prompt
from ..llm import Claude, bom_data, document_data
from ..models import Bom, Document, RequirementResult, RequirementsReport


class Compliance(StrEnum):
    COMPLIANT = "COMPLIANT"
    PARTIAL = "PARTIAL"
    NON_COMPLIANT = "NON-COMPLIANT"
    UNDETERMINED = "CANNOT DETERMINE"


OPEN = "NEEDS REVIEW"


class Assessed(BaseModel):
    location: str
    requirement_quote: str
    status: Compliance
    evidence_line_ids: list[str]
    explanation: str
    action: str


class Assessment(BaseModel):
    requirements: list[Assessed]


def _squash(text: str) -> str:
    return re.sub(r"[\s|]+", " ", text).strip().lower()


def run(boms: list[Bom], document: Document, context: str, term: str, claude: Claude | None = None) -> RequirementsReport:
    return _with_claude(boms, document, context, term, claude) if claude else _worksheet(boms, document)


def _with_claude(boms, document, context, term, claude) -> RequirementsReport:
    answer = claude.ask(f"{term} BOM Validator", prompt("rfq_bom_validator", term=term), {
        "solution_context": context, "requirements_file": document_data(document), "boms": [bom_data(b) for b in boms],
    }, Assessment)
    items, body = {i.id: i for b in boms for i in b.items}, _squash(document.text)
    report = RequirementsReport(document.filename, [])
    dropped = 0
    for r in answer.requirements:
        if not r.requirement_quote.strip() or _squash(r.requirement_quote) not in body:
            dropped += 1
            continue
        real = [e for e in r.evidence_line_ids if e in items]
        status, explanation = r.status, r.explanation
        if status in (Compliance.COMPLIANT, Compliance.PARTIAL) and not real:
            status = Compliance.UNDETERMINED
            explanation += " No BOM line was cited, so this was changed to CANNOT DETERMINE."
        report.results.append(RequirementResult(f"R{len(report.results) + 1}", r.location, r.requirement_quote, status.value,
                                                [_cite(items[e]) for e in real], explanation, r.action))
    if dropped:
        report.notes.append(f"{dropped} requirements were dropped because their wording is not in the file.")
    if not report.results:
        report.notes.append("No requirements were found in this file.")
    return report


def _cite(item) -> str:
    return f"BOM {item.id[1:].split('-')[0]} row {item.row}: {item.qty_text} x {item.description[:70]}"


MODAL = re.compile(r"\b(shall|must|required?|requires|minimum|at least|mandatory|should|needs? to)\b", re.I)
STOP = set("the and for with that this shall must should will have has are all any each per from include including provide "
           "provided required require requires minimum least vendor bidder supplier solution proposed system systems support".split())


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9][a-z0-9.+-]{2,}", text.lower())} - STOP


def _worksheet(boms: list[Bom], document: Document) -> RequirementsReport:
    items = [(i, _words(i.description)) for b in boms for i in b.items]
    report = RequirementsReport(document.filename, [], [
        "Claude was off, so no requirement was judged. This is a worksheet: the BOM lines share words with the "
        "requirement and are not evidence of compliance."
    ])
    for where, text in document.sections:
        for sentence in re.split(r"(?<=[.;])\s+|\n(?=\s*(?:[-•*]|\d+[.)]))", text):
            sentence = " ".join(sentence.split())
            if len(sentence) < 15 or not MODAL.search(sentence):
                continue
            wanted = _words(sentence)
            scored = sorted(((len(wanted & words), -n) for n, (_, words) in enumerate(items)), reverse=True)
            near = [items[-n][0] for score, n in scored[:3] if score]
            report.results.append(RequirementResult(f"R{len(report.results) + 1}", where, sentence, OPEN,
                                                    [_cite(i) for i in near], "Not assessed."))
    if not report.results:
        report.notes.append("No sentences with requirement wording (shall, must, at least and so on) were found.")
    return report
