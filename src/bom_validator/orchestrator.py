"""The orchestrator: reads the files, runs the workstreams in parallel, assembles the result."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from . import checks, report
from .agents import (
    bom_qa,
    bom_visualizer,
    html_to_pptx_converter,
    line_reviewer,
    rfq_bom_validator,
    supply_chain_risk_advisor,
)
from .classify import classify
from .config import Settings
from .llm import AgentError, Claude
from .markings import find_in_file
from .models import (
    Bom,
    CheckResult,
    CustomerSafeInput,
    Document,
    QaResult,
    RequirementsReport,
    SupplyAdvisory,
)
from .readers import UnreadableFile, read_bom, read_document

MAX_BOMS, MAX_SUPPORTING = 10, 3


@dataclass
class Upload:
    path: Path
    filename: str

    @classmethod
    def of(cls, path: str | Path) -> Upload:
        return cls(Path(path), Path(path).name)


@dataclass
class Request:
    boms: list[Upload]
    region: str
    context: str = ""
    requirements: Upload | None = None
    compare: bool = False
    visualize: bool = False
    present: bool = False
    supporting: list[Upload] = field(default_factory=list)
    allow_marked: bool = False  # the user confirmed that marked files may be sent to Claude


@dataclass
class Result:
    folder: Path
    term: str
    boms: list[Bom] = field(default_factory=list)
    checks: dict[int, list[CheckResult]] = field(default_factory=dict)
    cross: list[tuple[str, str]] = field(default_factory=list)
    supply: SupplyAdvisory | None = None
    requirements: RequirementsReport | None = None
    qa: list[QaResult] = field(default_factory=list)
    html: Path | None = None
    pptx: Path | None = None
    pdf: Path | None = None
    presentation_note: str = ""
    notes: list[str] = field(default_factory=list)
    markings: list[str] = field(default_factory=list)
    used_claude: bool = False


class NoReadableBom(Exception):
    pass


def run(request: Request, settings: Settings, folder: Path, claude: Claude | None = None,
        progress: Callable[[str], None] = lambda _: None) -> Result:
    if not request.boms or len(request.boms) > MAX_BOMS:
        raise ValueError(f"Provide 1 to {MAX_BOMS} BOM files.")
    if len(request.supporting) > MAX_SUPPORTING:
        raise ValueError(f"Provide at most {MAX_SUPPORTING} supporting documents.")
    result = Result(folder, settings.requirements_term)
    internal, customer = folder / "internal", folder / "customer"
    internal.mkdir(parents=True, exist_ok=True)

    progress("Reading the files")
    claude = _apply_markings(request, result, claude)
    result.used_claude = claude is not None
    for index, upload in enumerate(request.boms, 1):
        try:
            result.boms.append(read_bom(upload.path, index, upload.filename))
        except UnreadableFile as exc:
            result.notes.append(f"{exc}. The run continued without it. Upload it again in a new run.")
    if not result.boms:
        raise NoReadableBom(" ".join(result.notes))
    supporting: list[Document] = []
    for upload in request.supporting:
        try:
            supporting.append(read_document(upload.path, upload.filename))
        except UnreadableFile as exc:
            result.notes.append(f"Supporting document skipped: {exc}.")
    requirements = _read_requirements(request, result, settings.requirements_term)

    progress("Classifying BOM lines")
    for bom in result.boms:
        classify(bom, settings.quantity_basis)
        if claude:
            try:
                line_reviewer.run(claude, bom, settings.quantity_basis)
            except AgentError as exc:
                bom.notes.append(f"Only the fixed rules classified this BOM. {exc}.")

    # The visualization agents receive this object and nothing else from the run.
    safe = CustomerSafeInput(result.boms, request.context, supporting)
    progress("Running the checks and sub-agents")
    with ThreadPoolExecutor(max_workers=4) as pool:
        validation = pool.submit(lambda: {b.index: checks.validate(b, request.context) for b in result.boms})
        supply = pool.submit(supply_chain_risk_advisor.run, result.boms, request.region, request.context,
                             settings.sources_dir, claude)
        compared = pool.submit(rfq_bom_validator.run, result.boms, requirements, request.context,
                               settings.requirements_term, claude) if requirements else None
        visual = pool.submit(_visual_pipeline, safe, request.present, customer, settings, claude, progress) if request.visualize else None
        result.checks = validation.result()
        result.supply = supply.result()
        if compared:
            try:
                result.requirements = compared.result()
            except AgentError as exc:
                result.notes.append(f"The {settings.requirements_term} comparison did not finish. {exc}.")
        if visual:
            try:
                result.qa, result.html, result.pptx, result.pdf, result.presentation_note = visual.result()
            except AgentError as exc:
                result.notes.append(f"The visualization was not made. {exc}.")
    if request.present and not request.visualize:
        result.presentation_note = "The presentation was not made because it needs the visualization."
    if len(result.boms) > 1:
        result.cross = checks.cross_bom(result.boms)

    progress("Writing the report")
    blocks = report.build(result)
    (internal / "report.md").write_text(report.to_markdown(blocks), "utf-8")
    (internal / "report.html").write_text(report.to_html(blocks), "utf-8")
    (internal / "run.json").write_text(json.dumps({
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
        "files": [u.filename for u in request.boms], "region": request.region,
        "model": settings.model if claude else None, "tokens": dict(claude.usage) if claude else {},
        "qa": [q.decision for q in result.qa],
    }, indent=2), "utf-8")
    progress("Done")
    return result


def _apply_markings(request: Request, result: Result, claude: Claude | None) -> Claude | None:
    uploads = [*request.boms, *request.supporting, *([request.requirements] if request.compare and request.requirements else [])]
    for upload in uploads:
        if marking := find_in_file(upload.path, upload.filename):
            result.markings.append(f"{upload.filename}: {marking}")
    if result.markings and claude and not request.allow_marked:
        result.notes.append("Claude was not used, because a file has a restrictive marking and sending it was not approved. "
                            "The results below come from the fixed rules.")
        return None
    return claude


def _read_requirements(request: Request, result: Result, term: str) -> Document | None:
    if not request.compare:
        return None
    if request.requirements is None:
        result.notes.append(f"The {term} comparison did not run because no {term} file was provided. Upload one and run again.")
        return None
    try:
        return read_document(request.requirements.path, request.requirements.filename)
    except UnreadableFile as exc:
        result.notes.append(f"The {term} comparison did not run: {exc}. Upload a readable file and run again.")
        return None


def _visual_pipeline(safe: CustomerSafeInput, present: bool, folder: Path, settings: Settings, claude: Claude | None,
                     progress: Callable[[str], None]) -> tuple[list[QaResult], Path, Path | None, Path | None, str]:
    folder.mkdir(parents=True, exist_ok=True)
    reviews: list[QaResult] = []
    html = bom_visualizer.run(safe, claude)
    for round_ in range(1, bom_qa.MAX_ROUNDS + 1):
        progress(f"BOM QA round {round_} of {bom_qa.MAX_ROUNDS}")
        qa = bom_qa.run(safe, html, round_, claude)
        reviews.append(qa)
        if qa.approved or qa.decision == "REJECTED" or round_ == bom_qa.MAX_ROUNDS:
            break
        html = bom_visualizer.run(safe, claude, html, qa.findings)
    qa = reviews[-1]
    if not qa.approved:
        # A draft must not sit in the customer folder.
        path = folder.parent / "internal" / "DRAFT-visualization.html"
        path.write_text(html, "utf-8")
        return reviews, path, None, None, "The presentation was not made because the visualization did not pass QA." if present else ""
    path = folder / "visualization.html"
    path.write_text(html, "utf-8")
    if not present:
        return reviews, path, None, None, ""
    progress("Building the presentation")
    pptx, pdf, notes = html_to_pptx_converter.run(html, safe, folder, settings.pptx_template, claude)
    return reviews, path, pptx, pdf, " ".join(notes)
