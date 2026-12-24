"""Data passed between the orchestrator and the sub-agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import BaseModel


class Status(StrEnum):
    PASS = "PASS"
    FLAG = "FLAG"
    MISSING = "MISSING"


class Category(StrEnum):
    SERVER = "server"
    STORAGE = "storage"
    SWITCH = "switch"
    PDU = "pdu"
    RACK = "rack"
    NIC = "nic"
    HBA = "hba"
    CABLE = "cable"
    TRANSCEIVER = "transceiver"
    POWER_SUPPLY = "power_supply"
    POWER_CORD = "power_cord"
    DRIVE = "drive"
    CPU = "cpu"
    MEMORY = "memory"
    GPU = "gpu"
    RAIL = "rail"
    BEZEL = "bezel"
    CMA = "cma"
    BMC_LICENSE = "bmc_license"
    MGMT_LICENSE = "mgmt_license"
    STORAGE_LICENSE = "storage_license"
    SOFTWARE = "software"
    DEPLOYMENT = "deployment_service"
    SUPPORT = "support"
    EXCLUDED = "excluded"  # an explicit "no rails" or "no bezel" option
    OTHER = "other"


DEVICES = (Category.SERVER, Category.STORAGE, Category.SWITCH)


@dataclass
class LineItem:
    id: str  # "B1-L7": BOM number and running line number
    sheet: str
    ref: str  # where the line is in the file: "row 12", or "line 1.1.4" if lines are numbered
    sku: str
    description: str
    listed_qty: float | None
    qty: float = 1
    section: str = ""  # the product or numbered group the line is in
    systems: float = 1  # how many of that product are ordered, if the file says so
    module: str = ""  # the option heading, such as "Rack Rails", if the file has one
    parent: str | None = None  # id of the device line this component sits under
    vendor: str | None = None  # key in vendors.toml
    category: Category = Category.OTHER
    speeds: tuple[str, ...] = ()  # "25GbE", "32Gb FC"
    ports: int | None = None  # ports per adapter, or far-end connections per cable
    copper: bool = False
    pack: int = 1  # units inside one line, such as "(1+1)" power supplies or "QTY 2" cords
    response: str | None = None  # "next business day" or "4 hours"
    sed: bool = False
    fips: bool | None = None
    support_level: str | None = None  # basic | standard | premium
    term_years: int | None = None
    term_months: int | None = None  # from a duration column, if the file has one
    rack_units: int | None = None

    @property
    def text(self) -> str:
        return f"{self.sku} {self.description}".strip()

    @property
    def qty_text(self) -> str:
        return f"{self.qty:g}"


@dataclass
class Bom:
    index: int
    filename: str
    items: list[LineItem]
    notes: list[str] = field(default_factory=list)  # assumptions and data-quality notes
    preamble: str = ""  # text above the line items, such as "Federal Government: Yes"

    @property
    def label(self) -> str:
        return f"BOM {self.index}: {self.filename}"

    def of(self, *categories: Category) -> list[LineItem]:
        return [i for i in self.items if i.category in categories]

    def total(self, *categories: Category) -> float:
        return sum(i.qty for i in self.of(*categories))

    def children(self, device: LineItem) -> list[LineItem]:
        return [i for i in self.items if i.parent == device.id]


@dataclass
class Document:
    """A supporting document, requirements file or supply-chain source, split by location."""

    filename: str
    sections: list[tuple[str, str]]  # (location such as "page 3", text)

    @property
    def text(self) -> str:
        return "\n".join(t for _, t in self.sections)


@dataclass
class CheckResult:
    category: str
    item: str
    status: Status
    details: str
    action: str = ""


@dataclass
class CustomerSafeInput:
    """Everything the customer-facing agents may see.

    Validation results, supply-chain findings and the requirements comparison have no field
    here on purpose, so they cannot reach the visualization or the presentation.
    """

    boms: list[Bom]
    context: str = ""
    supporting: list[Document] = field(default_factory=list)


class Finding(BaseModel):
    severity: str  # critical | major | minor
    location: str
    problem: str
    remediation: str


@dataclass
class QaResult:
    round: int
    decision: str  # PASS | PASS_WITH_WARNINGS | REWORK_REQUIRED | REJECTED
    findings: list[Finding]

    @property
    def approved(self) -> bool:
        return self.decision in ("PASS", "PASS_WITH_WARNINGS")


@dataclass
class SupplyFinding:
    line_id: str
    sku: str
    description: str
    status: str
    replacement: str
    publication: str
    published: str
    link: str
    note: str = ""


@dataclass
class SupplyAdvisory:
    state: str  # complete | partial | blocked
    region: str
    findings: list[SupplyFinding] = field(default_factory=list)
    assessed: int = 0
    total: int = 0
    gaps: list[str] = field(default_factory=list)


@dataclass
class RequirementResult:
    id: str
    location: str
    requirement: str
    status: str
    evidence: list[str]
    explanation: str
    action: str = ""


@dataclass
class RequirementsReport:
    filename: str
    results: list[RequirementResult]
    notes: list[str] = field(default_factory=list)
