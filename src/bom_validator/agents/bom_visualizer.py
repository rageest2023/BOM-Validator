"""BOM Visualizer: builds the interactive HTML digital twin.

Every quantity, model and specification is copied from the BOM by code. Claude writes only
the title, summary, highlights and device roles, and BOM QA checks those words.
"""

from __future__ import annotations

import json
from collections import defaultdict
from importlib import resources
from typing import Any

from pydantic import BaseModel

from ..classify import vendor_name
from ..config import prompt
from ..llm import Claude, bom_data, document_data
from ..models import DEVICES, Bom, Category, CustomerSafeInput, Finding
from ..models import Category as C

RACK_UNITS = 42
GROUPS = {
    C.CPU: "Compute", C.GPU: "Compute", C.MEMORY: "Memory", C.DRIVE: "Drives",
    C.NIC: "Network", C.HBA: "Network", C.CABLE: "Network", C.TRANSCEIVER: "Network",
    C.POWER_SUPPLY: "Power", C.POWER_CORD: "Power", C.PDU: "Power",
    C.RAIL: "Rack", C.BEZEL: "Rack", C.CMA: "Rack", C.RACK: "Rack",
    C.BMC_LICENSE: "Software", C.MGMT_LICENSE: "Software", C.STORAGE_LICENSE: "Software", C.SOFTWARE: "Software",
    C.DEPLOYMENT: "Services", C.SUPPORT: "Services",
    C.SERVER: "Servers", C.STORAGE: "Storage", C.SWITCH: "Switches",
}  # fmt: skip


class Highlight(BaseModel):
    heading: str
    text: str


class Role(BaseModel):
    line_id: str
    role: str


class Narrative(BaseModel):
    title: str
    subtitle: str
    summary: str
    highlights: list[Highlight]
    device_roles: list[Role]


def run(source: CustomerSafeInput, claude: Claude | None = None,
        previous_html: str | None = None, remediation: list[Finding] | None = None) -> str:
    facts = build_facts(source.boms)
    if claude:
        data: dict[str, Any] = {
            "solution_context": source.context,
            "boms": [bom_data(b) for b in source.boms],
            "supporting_documents": [document_data(d) for d in source.supporting],
        }
        if previous_html and remediation:
            data["previous_text"] = narrative_of(extract(previous_html))
            data["fix_these_findings"] = [f.model_dump() for f in remediation]
        text = claude.ask("BOM Visualizer", prompt("bom_visualizer"), data, Narrative)
    else:
        text = default_narrative(source, facts)
    roles = {r.line_id: r.role for r in text.device_roles}
    for device in facts["devices"]:
        device["role"] = roles.get(device["id"], "")
    model = {
        "title": text.title, "subtitle": text.subtitle, "summary": text.summary,
        "highlights": [h.model_dump() for h in text.highlights], **facts,
    }
    return render(model)


def default_narrative(source: CustomerSafeInput, facts: dict[str, Any]) -> Narrative:
    kinds = defaultdict(float)
    for d in facts["devices"]:
        kinds[d["kind"]] += d["qty"]
    names = {"server": "server", "storage": "storage system", "switch": "switch"}
    parts = [f"{n:g} {names[k]}{'' if n == 1 else 'es' if k == 'switch' else 's'}" for k, n in kinds.items()]
    listing = " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)
    return Narrative(
        title="Infrastructure solution overview",
        subtitle="",
        summary=f"The proposed solution includes {listing}." if listing
        else "The proposed solution includes the components listed below.",
        highlights=[],
        device_roles=[],
    )


def build_facts(boms: list[Bom]) -> dict[str, Any]:
    devices, inventory = [], []
    for bom in boms:
        for item in bom.items:
            group = GROUPS.get(item.category, "Other")
            inventory.append({
                "id": item.id, "bom": bom.index, "ref": item.ref, "sku": item.sku,
                "description": item.description, "qty": item.qty, "group": group,
            })
        for item in bom.of(*DEVICES):
            devices.append({
                "id": item.id, "bom": bom.index, "name": item.description, "vendor": vendor_name(item) if item.vendor else "",
                "kind": item.category.value, "qty": item.qty, "units": item.rack_units,
                "parts": [
                    {"group": GROUPS.get(c.category, "Other"), "description": c.description, "qty": c.qty}
                    for c in bom.children(item) if c.category is not Category.EXCLUDED
                ],
            })
    totals = {
        label: sum(i.qty * (i.pack if label == "Drives" else 1) for b in boms for i in b.of(*cats))
        for label, cats in (
            ("Servers", (C.SERVER,)), ("Storage systems", (C.STORAGE,)), ("Switches", (C.SWITCH,)),
            ("Drives", (C.DRIVE,)), ("GPUs", (C.GPU,)), ("PDUs", (C.PDU,)),
        )
    }
    return {
        "boms": [{"index": b.index, "name": b.filename.rsplit(".", 1)[0].replace("_", " ")} for b in boms],
        "totals": {k: v for k, v in totals.items() if v},
        "devices": devices,
        "racks": lay_out_racks(devices),
        "network": _network(boms),
        "inventory": inventory,
    }


def _network(boms: list[Bom]) -> list[dict[str, Any]]:
    """Adapter ports and links by speed. A link counts with the adapters that can run at its speed."""
    rows: dict[tuple[tuple[str, ...], bool], dict[str, float]] = defaultdict(lambda: {"ports": 0, "links": 0})
    items = [i for b in boms for i in b.items if i.speeds]
    for item in items:
        if item.category in (C.NIC, C.HBA):
            rows[item.speeds, item.copper]["ports"] += item.qty * (item.ports or 1)
    adapters = sorted(rows, key=lambda k: len(k[0]))
    for item in items:
        if item.category in (C.CABLE, C.TRANSCEIVER):
            match = (k for k in adapters if k[1] == item.copper and set(k[0]) & set(item.speeds))
            rows[next(match, (item.speeds, item.copper))]["links"] += item.qty
    return [{"speed": "/".join(s) + (" copper (RJ45)" if copper else ""), **v}
            for (s, copper), v in sorted(rows.items(), key=lambda kv: _speed_key(kv[0][0][0]))]


def _speed_key(speed: str) -> tuple[bool, int]:
    digits = "".join(c for c in speed.split("G")[0] if c.isdigit())
    return ("FC" in speed, int(digits or 0))


def lay_out_racks(devices: list[dict]) -> list[list[dict]]:
    """Place each device in 42U racks: switches from the top, storage then servers from the
    bottom. The BOM holds no rack positions, so the layout is illustrative."""
    def expand(kind: str) -> list[tuple[str, int]]:
        default = 1 if kind == "switch" else 2
        return [(d["id"], min(d["units"] or default, RACK_UNITS))
                for d in devices if d["kind"] == kind for _ in range(int(d["qty"]))]

    racks: list[list[dict]] = []
    low: list[int] = []   # next free unit from the bottom of each rack
    high: list[int] = []  # next free unit from the top of each rack
    for kind in ("switch", "storage", "server"):
        for device, units in expand(kind):
            spot = next((r for r in range(len(racks)) if high[r] - low[r] + 1 >= units), None)
            if spot is None:
                racks.append([])
                low.append(1)
                high.append(RACK_UNITS)
                spot = len(racks) - 1
            if kind == "switch":
                bottom = high[spot] - units + 1
                high[spot] -= units
            else:
                bottom = low[spot]
                low[spot] += units
            racks[spot].append({"device": device, "bottom": bottom, "units": units})
    return racks


PLACEHOLDER = "__TWIN_DATA__"
OPEN, CLOSE = '<script type="application/json" id="twin-data">', "</script>"


def template() -> str:
    return resources.files("bom_validator").joinpath("templates", "twin.html").read_text("utf-8")


def render(model: dict[str, Any]) -> str:
    # Escaping "<" stops any text in a BOM from closing the script element.
    return template().replace(PLACEHOLDER, json.dumps(model, ensure_ascii=False).replace("<", "\\u003c"))


def extract(html: str) -> dict[str, Any]:
    """Read the data back out of the HTML. Raises ValueError if it is not there."""
    start = html.index(OPEN) + len(OPEN)
    return json.loads(html[start : html.index(CLOSE, start)])


def narrative_of(model: dict[str, Any]) -> dict[str, Any]:
    return {
        **{k: model.get(k, "") for k in ("title", "subtitle", "summary", "highlights")},
        "device_roles": [{"line_id": d["id"], "role": d["role"]} for d in model.get("devices", []) if d.get("role")],
    }
