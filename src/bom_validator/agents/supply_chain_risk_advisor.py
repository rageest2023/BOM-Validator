"""Supply Chain Risk Advisor: internal advisory from your organization's accepted sources.

It reports only what a source states about a part number that is in the BOM. Claude, when
enabled, reads prose bulletins, and code then confirms each finding against the bulletin.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from ..classify import vendor_name
from ..config import prompt
from ..llm import AgentError, Claude, bom_data, document_data
from ..models import Bom, Document, LineItem, SupplyAdvisory, SupplyFinding
from ..readers import UnreadableFile, read_document

DISCLAIMER = (
    "Internal use only. These findings are time-sensitive. Confirm every item in the vendor's quoting "
    "system before you make any commitment to a customer."
)
TOO_BROAD = {"", "global", "worldwide", "world", "international", "any", "all", "various", "tbd", "tbc", "n/a", "na", "unknown", "multiple"}
COLUMNS = ("part_number", "vendor", "status", "replacement", "regions", "publication", "published", "link", "note")


@dataclass
class Record:
    part_number: str
    vendor: str
    status: str
    replacement: str
    regions: str
    publication: str
    published: str
    link: str
    note: str


class Extracted(BaseModel):
    line_id: str
    status: str
    replacement: str
    regions: str
    published: str
    link: str
    quote: str


class Extraction(BaseModel):
    findings: list[Extracted]


def normal(part: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", part.upper())


def part_numbers(item: LineItem) -> list[str]:
    """Some exports list several part numbers on one line, separated by commas."""
    return [n for p in re.split(r"[,;]", item.sku) if (n := normal(p))]


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def load_sources(folder: Path) -> tuple[list[Record], list[Document], list[str]]:
    records, documents, gaps = [], [], []
    if not folder.is_dir():
        return records, documents, gaps
    for path in sorted(folder.iterdir()):
        name = path.name
        if name.startswith(".") or name.lower() == "readme.md" or ".example." in name or not path.is_file():
            continue
        try:
            if path.suffix.lower() == ".csv":
                with path.open(encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f)
                    if lacking := set(COLUMNS[:3] + COLUMNS[4:7]) - set(reader.fieldnames or []):
                        gaps.append(f"{name} was skipped because it lacks these columns: {', '.join(sorted(lacking))}.")
                        continue
                    for n, row in enumerate(reader, 2):
                        record = Record(**{c: (row.get(c) or "").strip() for c in COLUMNS})
                        if not all((record.part_number, record.status, record.regions, record.publication, record.published)):
                            gaps.append(f"{name} row {n} was skipped because a required value is empty.")
                        else:
                            records.append(record)
            else:
                documents.append(read_document(path))
        except (UnreadableFile, UnicodeDecodeError, csv.Error) as exc:
            gaps.append(f"{name} could not be read: {exc}.")
    return records, documents, gaps


def covers(regions: str, region: str) -> bool:
    listed = {squash(r) for r in re.split(r"[;,|]", regions)}
    return squash(region) in listed or bool(listed & {"global", "worldwide", "all regions"})


def run(boms: list[Bom], region: str, context: str, sources_dir: Path, claude: Claude | None = None) -> SupplyAdvisory:
    lines = [i for b in boms for i in b.items]
    advisory = SupplyAdvisory("blocked", region.strip(), total=len(lines))
    if squash(region) in TOO_BROAD:
        advisory.gaps.append("Deployment Country or Region is missing or too broad. Enter the country or region and run again.")
        return advisory
    records, documents, gaps = load_sources(sources_dir)
    advisory.gaps += gaps
    if not records and not documents:
        advisory.gaps.append("No accepted supply-chain sources are set up. See sources/README.md.")
        return advisory

    assessed: set[str] = set()
    elsewhere: list[LineItem] = []
    by_part: dict[str, list[Record]] = {}
    for r in records:
        by_part.setdefault(normal(r.part_number), []).append(r)
    for item in lines:
        name = vendor_name(item).lower()
        hits = [r for p in dict.fromkeys(part_numbers(item)) for r in by_part.get(p, []) if (not r.vendor or r.vendor.lower() == name)]
        here = [r for r in hits if covers(r.regions, region)]
        if hits and not here:
            elsewhere.append(item)
        for r in here:
            assessed.add(item.id)
            advisory.findings.append(SupplyFinding(item.id, item.sku, item.description, r.status, r.replacement,
                                                   r.publication, r.published, r.link, r.note))
    if elsewhere:
        advisory.gaps.append(f"Sources cover {len(elsewhere)} more lines, but not for {region}.")
    if documents and claude:
        for document in documents:
            _read_bulletin(claude, document, boms, region, context, advisory, assessed)
    elif documents:
        advisory.gaps.append(f"{len(documents)} prose bulletins were not read because Claude is off: "
                             f"{', '.join(d.filename for d in documents)}.")

    advisory.assessed = len(assessed)
    covered = {vendor_name(i) for i in lines if i.id in assessed}
    if missing := sorted({vendor_name(i) for i in lines} - covered):
        advisory.gaps.append(f"No accepted source matched any item from: {', '.join(missing)}.")
    if advisory.assessed < advisory.total:
        advisory.gaps.append(f"{advisory.total - advisory.assessed} lines were not assessed. This says nothing about their availability.")
    if advisory.assessed:
        advisory.state = "partial" if advisory.gaps else "complete"
    return advisory


def _read_bulletin(claude: Claude, document: Document, boms: list[Bom], region: str, context: str,
                   advisory: SupplyAdvisory, assessed: set[str]) -> None:
    try:
        answer = claude.ask("Supply Chain Risk Advisor", prompt("supply_chain_risk_advisor"), {
            "deployment_region": region, "solution_context": context,
            "boms": [bom_data(b) for b in boms], "source": document_data(document),
        }, Extraction)
    except AgentError as exc:
        advisory.gaps.append(f"{document.filename} was not assessed. {exc}.")
        return
    items, body, dropped = {i.id: i for b in boms for i in b.items}, squash(document.text), 0
    for f in answer.findings:
        item, quote = items.get(f.line_id), squash(f.quote)
        # Keep a finding only if the bulletin really says it about this part number.
        proven = (item and quote and quote in body and any(p in normal(quote) for p in part_numbers(item))
                  and (not f.replacement or normal(f.replacement) in normal(document.text))
                  and (not f.link or squash(f.link) in body))
        if not proven:
            dropped += 1
        elif covers(f.regions, region):
            assessed.add(item.id)
            advisory.findings.append(SupplyFinding(item.id, item.sku, item.description, f.status, f.replacement,
                                                   document.filename, f.published or "date not stated", f.link, f'"{f.quote}"'))
        else:
            advisory.gaps.append(f"{document.filename} covers {item.sku}, but not clearly for {region}.")
    if dropped:
        advisory.gaps.append(f"{dropped} findings from {document.filename} were dropped because the text did not support them.")
