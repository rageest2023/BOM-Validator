"""The seven-category BOM validation and the cross-BOM summary. No AI is involved here."""

from __future__ import annotations

import re
from collections import defaultdict

from .classify import has_cma, vendor_name
from .config import vendors
from .models import DEVICES, Bom, CheckResult, LineItem, Status
from .models import Category as C

PASS, FLAG, MISSING = Status.PASS, Status.FLAG, Status.MISSING
REGULATED = re.compile(
    r"\b(government|federal|defen[cs]e|public sector|military|health ?care|hospital|medical|patient|"
    r"bank(ing)?|financ(e|ial)|fsi|insurance|payments?|hipaa|pci|fedramp|cjis)\b",
    re.I,
)
LEVELS = ("basic", "standard", "premium")


def _n(value: float) -> str:
    return f"{value:g}"


def _ids(items: list[LineItem]) -> str:
    shown = ", ".join(f"{i.ref}" for i in items[:6])
    return shown + (f" and {len(items) - 6} more" if len(items) > 6 else "")


def _names(items: list[LineItem]) -> str:
    return "; ".join(f"{_n(i.qty)} x {i.description[:70]} ({i.ref})" for i in items[:5]) + (
        f"; and {len(items) - 5} more lines" if len(items) > 5 else ""
    )


def cabling(bom: Bom) -> list[CheckResult]:
    cat = "1. Cabling"
    adapters = bom.of(C.NIC, C.HBA)
    links = bom.of(C.CABLE, C.TRANSCEIVER)
    if not adapters:
        return [
            CheckResult(cat, "Network adapters", FLAG, "No NIC, HBA or mezzanine card was recognized in this BOM.",
                        "Confirm how the solution connects to the network.")
            if bom.of(C.SERVER)
            else CheckResult(cat, "Network adapters", PASS, "Not applicable: no servers or adapters in this BOM.")
        ]
    out, by_speed = [], defaultdict(list)
    for a in adapters:
        if a.copper or a.speeds == ("1GbE",):
            out.append(CheckResult(cat, a.description, PASS, f"RJ45 copper ports need no transceiver ({a.ref})."))
        else:
            by_speed[a.speeds].append(a)
    for speeds, group in sorted(by_speed.items()):
        if not speeds:
            out.append(CheckResult(cat, "Adapter speed not stated", FLAG, f"No port speed found for {_names(group)}.",
                                   "Confirm the port speed, then match cables or transceivers to it."))
            continue
        assumed = [a for a in group if a.ports is None]
        needed = sum(a.qty * (a.ports or 1) for a in group)
        matching = [x for x in links if set(x.speeds) & set(speeds)]
        have = sum(x.qty * (x.ports or 1 if x.category is C.CABLE else 1) for x in matching)
        label = "/".join(speeds)
        detail = f"{_n(needed)} {label} ports on {_names(group)}. Matching cables and transceivers cover {_n(have)}."
        if assumed:
            detail += f" Port count not stated for {_ids(assumed)}, so one port each was assumed."
        if len(speeds) > 1:
            detail += " The adapter supports several speeds, and a cable or transceiver at any of them was accepted."
        if not matching:
            out.append(CheckResult(cat, f"{label} connectivity", FLAG, detail,
                                   f"Add {label} DAC cables, or transceivers with fiber, for the ports in use."))
        elif have < needed:
            out.append(CheckResult(cat, f"{label} connectivity", FLAG, detail,
                                   f"Add {label} cables or transceivers for {_n(needed - have)} ports, or confirm they stay unused."))
        else:
            out.append(CheckResult(cat, f"{label} connectivity", PASS, detail))
    unclear = [x for x in links if not x.speeds and not x.copper]
    if unclear:
        out.append(CheckResult(cat, "Cable speed not stated", FLAG, f"No speed found for {_names(unclear)}.",
                               "Confirm that these match the adapter ports."))
    return out


def _stated_supplies(device: LineItem) -> int:
    m = re.search(r"\b(\d)\s?x\s?psu", device.description, re.I)
    return int(m[1]) if m else 0


def power(bom: Bom) -> list[CheckResult]:
    cat = "2. Power cables"
    supplies, spares = bom.of(C.POWER_SUPPLY), []
    if any(i.section for i in bom.items):  # with product groups, a supply outside any device is a spare
        spares = [p for p in supplies if p.parent is None]
        supplies = [p for p in supplies if p.parent]
    cords = sum(i.qty * i.pack for i in bom.of(C.POWER_CORD))
    needed = sum(p.qty * p.pack for p in supplies)
    unknown = []
    for d in bom.of(*DEVICES):
        if not any(c.category is C.POWER_SUPPLY for c in bom.children(d)):
            if stated := _stated_supplies(d):
                needed += d.qty * stated
            else:
                unknown.append(d)
    if not needed and not unknown:
        return [CheckResult(cat, "Power cords", PASS, "Not applicable: no powered devices in this BOM.")]
    out, extra = [], f" {_n(sum(p.qty for p in spares))} spare power supplies are not counted." if spares else ""
    if not cords:
        out.append(CheckResult(cat, "Power cords", MISSING,
                               f"{_n(needed)} power supplies and no power cords or jumper cords in the BOM.{extra}" if needed
                               else f"No power cords in the BOM for {_names(unknown)}.",
                               "Add power cords that match the PDU outlets (for example C13 to C14 or C19 to C20)."))
    elif cords < needed:
        out.append(CheckResult(cat, "Power cords", FLAG, f"{_n(needed)} power supplies but only {_n(cords)} power cords.{extra}",
                               f"Add {_n(needed - cords)} power cords so every redundant supply is connected."))
    else:
        if needed and cords >= 2 * needed:
            extra += " That is at least two per supply, so confirm that every cord type is wanted."
        out.append(CheckResult(cat, "Power cords", PASS, f"{_n(cords)} power cords for {_n(needed)} listed power supplies.{extra}"))
    short = []
    for d in bom.of(*DEVICES):  # a surplus on one device must not hide a shortage on another
        parts = bom.children(d)
        have = sum(p.qty * p.pack for p in parts if p.category is C.POWER_CORD)
        want = sum(p.qty * p.pack for p in parts if p.category is C.POWER_SUPPLY) or d.qty * _stated_supplies(d)
        if 0 < have < want:
            short.append(f"{d.description[:60]} ({d.ref}) has {_n(have)} cords for {_n(want)} supplies")
    if short and cords >= needed:
        out.append(CheckResult(cat, "Power cords per device", FLAG, f"{'; '.join(short)}.", "Match the cords to each device."))
    if unknown and cords:
        out.append(CheckResult(cat, "Power supply count not stated", FLAG,
                               f"No power supply line under {_names(unknown)}, so its cord count could not be checked.",
                               "Confirm the number of power supplies and cords for these devices."))
    return out


def deployment(bom: Bom) -> list[CheckResult]:
    cat, services = "3. Deployment services", bom.of(C.DEPLOYMENT)
    declined = [i for i in bom.of(C.EXCLUDED) if re.search(r"install|deploy", i.description, re.I)]
    if not services:
        stated = f" The BOM states: {_names(declined)}." if declined else ""
        return [CheckResult(cat, "Deployment services", MISSING, f"No deployment service is present for any hardware.{stated}",
                            "Add installation, configuration or rack integration services from the vendor or a partner.")]
    devices = bom.of(*DEVICES)
    covered = [d for d in devices if any(c.category is C.DEPLOYMENT for c in bom.children(d))]
    bare = [d for d in devices if d not in covered]
    if covered and bare:
        return [CheckResult(cat, "Deployment services", FLAG,
                            f"Found {_names(services)}. No service is listed under {_names(bare)}.",
                            "Confirm whether the listed services cover these devices, or add services for them.")]
    return [CheckResult(cat, "Deployment services", PASS, f"Found {_names(services)}.")]


def encryption(bom: Bom, context: str) -> list[CheckResult]:
    cat, drives = "4. Self-encrypting drives", bom.of(C.DRIVE)
    # Quotes may say "Federal Government: Yes" above the line items. Skip answers of "No".
    stated = " ".join(x for x in bom.preamble.splitlines() if not re.search(r"\bno$", x.strip(), re.I))
    regulated = REGULATED.search(f"{re.sub(r'[_-]', ' ', bom.filename)} {context} {stated}")
    seds = [d for d in drives if d.sed]
    if seds:
        yes, no, unstated = ([d for d in seds if d.fips is f] for f in (True, False, None))
        kinds = "; ".join(f"{label}: {_names(g)}" for label, g in
                          (("FIPS", yes), ("Non-FIPS", no), ("FIPS status not stated", unstated)) if g)
        return [CheckResult(cat, "SED advisory", FLAG,
                            f"SED detected — confirm FIPS 140-2/140-3 compliance requirement with customer. {kinds}.",
                            "Confirm the certification level the customer needs, and the key management approach.")]
    if regulated and (drives or bom.of(C.SERVER, C.STORAGE)):
        return [CheckResult(cat, "Data-at-rest encryption", FLAG,
                            f'The context suggests a regulated customer ("{regulated[0]}") and no SEDs were found.',
                            "Ask whether data-at-rest encryption is required, and how it will be provided.")]
    return [CheckResult(cat, "Self-encrypting drives", PASS,
                        f"{_n(sum(d.qty * d.pack for d in drives))} drives, none self-encrypting, and no stated encryption requirement."
                        if drives else "Not applicable: no drives in this BOM.")]


def rack(bom: Bom) -> list[CheckResult]:
    cat, chassis = "5. Rack accessories", bom.total(C.SERVER, C.STORAGE)
    if not chassis:
        return [CheckResult(cat, "Rack accessories", PASS, "Not applicable: no server or storage chassis in this BOM.")]
    rails, bezels, cmas = bom.total(C.RAIL), bom.total(C.BEZEL), sum(i.qty for i in bom.items if has_cma(i))
    out = [
        CheckResult(cat, "Rack rails", PASS, f"{_n(rails)} rail kits for {_n(chassis)} server and storage chassis.")
        if rails >= chassis
        else CheckResult(cat, "Rack rails", FLAG, f"{_n(rails)} rail kits for {_n(chassis)} server and storage chassis.",
                         f"Add rack mounting hardware for {_n(chassis - rails)} chassis."),
        CheckResult(cat, "Bezels", PASS, f"{_n(bezels)} bezels for {_n(chassis)} chassis.")
        if bezels >= chassis
        else CheckResult(cat, "Bezels", FLAG, f"{_n(bezels)} bezels for {_n(chassis)} chassis.",
                         "Add bezels, or confirm that the customer does not want them."),
    ]
    if rails:
        out.append(
            CheckResult(cat, "Cable management arms", PASS, f"{_n(cmas)} cable management arms for {_n(rails)} rail kits.")
            if cmas >= rails
            else CheckResult(cat, "Cable management arms", FLAG,
                             f"{_n(cmas)} cable management arms for {_n(rails)} rail kits." if cmas
                             else "Rails are present but no cable management arm is.",
                             "Add cable management arms, or confirm that they are not needed.")
        )
    excluded = [i for i in bom.of(C.EXCLUDED) if re.search(r"rail|bezel|cable management|cma", i.description, re.I)]
    if excluded:
        out.append(CheckResult(cat, "Options excluded on purpose", FLAG, f"The BOM states: {_names(excluded)}.",
                               "Confirm the exclusion with the customer."))
    return out


def licensing(bom: Bom) -> list[CheckResult]:
    cat, servers, out = "6. Management licensing", bom.of(C.SERVER), []
    by_vendor: dict[str | None, list[LineItem]] = defaultdict(list)
    for s in servers:
        by_vendor[s.vendor].append(s)
    for key, group in by_vendor.items():
        count = sum(s.qty for s in group)
        if key is None:
            out.append(CheckResult(cat, "Remote management license", FLAG, f"Vendor not identified for {_names(group)}.",
                                   "Check whether full remote management needs a separate license."))
            continue
        v = vendors()[key]
        item = f"{v.name} {v.bmc} license".replace(f"{v.name} {v.name}", v.name)
        if v.bmc_included:
            out.append(CheckResult(cat, item, PASS, f"Remote management needs no separate license: {v.bmc_need}."))
            continue
        lines = [i for i in bom.of(C.BMC_LICENSE, C.MGMT_LICENSE) if v.matches("bmc_full", i.text)]
        partial = [i for i in bom.of(C.BMC_LICENSE) if v.matches("bmc_partial", i.text) and i not in lines]
        have = sum(i.qty for i in lines)
        if have >= count:
            out.append(CheckResult(cat, item, PASS, f"{_n(have)} qualifying licenses for {_n(count)} servers."))
        elif lines or partial:
            detail = f"{_n(have)} qualifying licenses for {_n(count)} servers."
            if partial:
                detail += f" {_names(partial)} does not include full remote console and virtual media."
            out.append(CheckResult(cat, item, FLAG, detail, f"Each server needs {v.bmc_need}."))
        else:
            out.append(CheckResult(cat, item, MISSING, f"No {v.bmc} license found for {_n(count)} servers.",
                                   f"Add {v.bmc_need} for each server."))
    if sum(s.qty for s in servers) > 1:
        fleet = [i for i in bom.of(C.MGMT_LICENSE, C.BMC_LICENSE)
                 if i.category is C.MGMT_LICENSE or (i.vendor and vendors()[i.vendor].matches("fleet", i.text))]
        out.append(CheckResult(cat, "Multi-server management", PASS, f"Found {_names(fleet)}.") if fleet
                   else CheckResult(cat, "Multi-server management", FLAG,
                                    f"{_n(bom.total(C.SERVER))} servers and no multi-server management license.",
                                    "Add a license or subscription, or confirm how the customer will manage the servers."))
    if arrays := bom.of(C.STORAGE):
        found = bom.of(C.STORAGE_LICENSE)
        out.append(CheckResult(cat, "Storage management", PASS, f"Found {_names(found)}.") if found
                   else CheckResult(cat, "Storage management", FLAG,
                                    f"No storage management or monitoring license is listed for {_names(arrays)}.",
                                    "Confirm whether the platform includes it or needs a license."))
    return out or [CheckResult(cat, "Management licenses", PASS, "Not applicable: no servers or storage in this BOM.")]


def support(bom: Bom) -> list[CheckResult]:
    cat, lines, devices = "7. Support consistency", bom.of(C.SUPPORT), bom.of(*DEVICES)
    if not lines:
        if not devices:
            return [CheckResult(cat, "Support coverage", PASS, "Not applicable: no hardware devices in this BOM.")]
        return [CheckResult(cat, "Support coverage", MISSING, f"No support line is present for {_names(devices)}.",
                            "Add support for every hardware component at one level and term.")]
    # The warranty that comes with a product is not a service level when a real service is listed too.
    included = re.compile(r"\b(limited|base|standard) warranty\b", re.I)
    lines = [i for i in lines if not included.search(i.text)] or lines
    out = []
    covered = {i.parent for i in lines if i.parent}
    bare = [d for d in devices if d.id not in covered]
    if bare and covered:
        out.append(CheckResult(cat, "Support coverage", FLAG, f"No support line under {_names(bare)}.",
                               "Add support for these devices, or confirm that a listed service covers them."))
    else:
        out.append(CheckResult(cat, "Support coverage", PASS, f"Found {_names(lines)}."))
    by_vendor = defaultdict(set)
    for i in lines:
        by_vendor[vendor_name(i)].add(i.support_level)
    kinds = {i.id: i.category for i in devices}
    described = "; ".join(
        f"{kinds[i.parent].value if i.parent in kinds else 'solution'}: {i.support_level or 'level not recognized'} ({i.ref})"
        for i in lines[:8]
    )
    if len(by_vendor) > 1:
        out.append(CheckResult(cat, "Support level", FLAG, f"Several vendors provide support ({', '.join(sorted(by_vendor))}). {described}.",
                               "Compare coverage hours, response or repair commitment, and term, not the names of the levels."))
    elif any(None in levels for levels in by_vendor.values()):
        out.append(CheckResult(cat, "Support level", FLAG, f"Some service levels were not recognized. {described}.",
                               "Confirm the service level of each support line."))
    elif any(len(levels) > 1 for levels in by_vendor.values()):
        rank = lambda kind: [LEVELS.index(i.support_level) for i in lines if kinds.get(i.parent) == kind]  # noqa: E731
        lower = [k.value for k in (C.STORAGE, C.SWITCH) if rank(C.SERVER) and rank(k) and min(rank(k)) < max(rank(C.SERVER))]
        extra = f" Servers have a higher level than {' and '.join(lower)}." if lower else ""
        out.append(CheckResult(cat, "Support level", FLAG, f"Support levels differ. {described}.{extra}",
                               "Align the support level across the solution, or confirm that the difference is intended."))
    else:
        out.append(CheckResult(cat, "Support level", PASS, f"All support lines are at one level. {described}."))
    responses = {i.response for i in lines if i.response}
    if len(responses) > 1:
        out.append(CheckResult(cat, "Support response time", FLAG,
                               "Response times differ. " + "; ".join(f"{r}: {', '.join(i.ref for i in lines if i.response == r)}" for r in sorted(responses)) + ".",
                               "Align the response time, or confirm that the difference is intended."))
    terms = {i.term_years for i in lines}
    listed = ", ".join((f"{t} year" + "s" * (t > 1)) if t else "not stated" for t in sorted(terms, key=lambda t: t or 0))
    out.append(CheckResult(cat, "Support term", PASS, f"All support lines are for {listed}.")
               if len(terms) == 1 and None not in terms
               else CheckResult(cat, "Support term", FLAG, f"Support terms found: {listed}.",
                                "Align the support duration across the solution."))
    return out


def validate(bom: Bom, context: str = "") -> list[CheckResult]:
    return [
        *cabling(bom), *power(bom), *deployment(bom), *encryption(bom, context),
        *rack(bom), *licensing(bom), *support(bom),
    ]


def cross_bom(boms: list[Bom]) -> list[tuple[str, str]]:
    """Return [(topic, finding)] for a solution with several BOMs."""
    levels, terms, shared, units, unknown = [], set(), [], 0.0, 0.0
    combos = set()
    for bom in boms:
        lines = bom.of(C.SUPPORT)
        found = sorted({(vendor_name(i), i.support_level or "unrecognized level") for i in lines})
        years = {i.term_years for i in lines if i.term_years}
        combos.add((tuple(found), tuple(sorted(years))))
        terms |= years
        text = ", ".join(f"{v} {level}" for v, level in found) or "no support lines"
        levels.append(f"BOM {bom.index}: {text}" + (f", {'/'.join(map(str, sorted(years)))} years" if years else ""))
        shared += [f"BOM {bom.index}: {_n(i.qty)} x {i.description[:70]}" for i in bom.of(C.SWITCH, C.PDU, C.RACK)]
        for d in bom.of(*DEVICES):
            if d.rack_units:
                units += d.rack_units * d.qty
            else:
                unknown += d.qty
    verdict = "Support is the same across BOMs." if len(combos) == 1 else "Support differs across BOMs."
    space = f"At least {_n(units)}U." if units else "Not stated in the BOMs."
    if unknown:
        space += f" {_n(unknown)} devices have no height in the BOM and are not counted."
    return [
        ("Support and warranty", f"{verdict} {'; '.join(levels)}."),
        ("Shared infrastructure", "; ".join(shared) + "." if shared else "No switches, PDUs or racks are listed in any BOM."),
        ("Total rack space", space),
    ]
