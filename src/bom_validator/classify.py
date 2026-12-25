"""Assign a vendor, a category and attributes to every BOM line with fixed rules.

The same BOM always gives the same result. When a language model is enabled, it may propose
corrections (see agents/line_reviewer.py), and each correction is listed in the report.
"""

from __future__ import annotations

import re

from .config import vendors
from .models import DEVICES, Bom, LineItem
from .models import Category as C


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.I)


# Words that mean a line naming a server model is a part of it, not the server itself.
PART_WORDS = _rx(
    r"\b(shipping|motherboard|system board|heat ?sink|fans?|riser|label|bezel|rails?|cable|cord|bracket|"
    r"documentation|placemat|marking|manual|guide|firmware|bios|tpm|trusted platform|licen[sc]e|kit|blank|filler|software)\b"
)
# These also describe a whole device ("storage array, dual controller"), so they count only
# before the first comma.
PART_WORDS_FIRST = _rx(r"\b(memory|dimm|processor|power suppl|psu|adapter|controller|module|backplane|drive cage)")
GENERIC_DEVICES = (
    (C.SWITCH, _rx(r"\b(top[- ]of[- ]rack|leaf|spine|ethernet|network|management|fibre channel|fc|san|tor)\s+switch\b|\b\d+-port\b.*\bswitch\b")),
    (C.STORAGE, _rx(r"\b(storage|flash|disk|nvme)\s+(array|appliance|enclosure|system)\b|\bdisk shelf\b|\bjbod\b|\bexpansion enclosure\b")),
    (C.SERVER, _rx(r"\b(rack|blade|compute|gpu|storage|tower)\s*(mount)?\s*(server|node)\b|\b[1248]u\b.*\bserver\b|\bserver chassis\b")),
)

# Parts and paperwork that often name the hardware they belong to. They are never a checked item.
IGNORED = _rx(
    r"heat ?sink|\briser\b|\bpassword\b|\bshipping\b|\bfans?\b|fan ?tray|\bblank|\bfiller\b|\bmotherboard\b|"
    r"\bmarking\b|\bdocumentation\b|\b(user|installation) (guide|manual)\b|\binstallation kit\b|\bshroud\b|"
    r"\bchassis\b|\bkeep your\b|\bbios\b|\btpm\b|trusted (platform )?module|\bconsole port\b"
)
# First match wins, so the order matters: accessories often name the server they fit.
RULES: tuple[tuple[C, re.Pattern], ...] = (
    (C.CMA, _rx(r"\b(cma|cable management arm)\b.*\brails?\b|^(?!.*\brails?\b).*(\bcma\b|\bcable management\b)")),
    (C.RAIL, _rx(r"\brails?\b|\breadyrails\b|\brack mount(ing)? kit\b")),  # may include a CMA, see has_cma
    (C.POWER_CORD, _rx(r"\b(power|jumper|line)\s*(supply\s*)?(cord|cable)s?\b|\bjumper power cord\b|\bc13\b.*\bc14\b|\bc14\b.*\bc13\b|\bc19\b.*\bc20\b|\bnema\b.*\b(cord|cable|c13|c19)\b")),
    (C.BEZEL, _rx(r"\bbezel\b")),
    (C.TRANSCEIVER, _rx(r"\btransceivers?\b|(?<!w/o )(?<!no )(?<!without )\boptics?\b(?!.*\bcable\b)|\boptical module\b|\bsfp[ -]?(10|25)g-[slce]r\b|\bqsfp-\d+g-\w*r\d?\b")),
    (C.CABLE, _rx(r"\b(dac|aoc)\b(?!-)|\bg?base-?cu\d*\b|\bsfp\S*\s+cable\b|\bdirect[- ]attach|\btwinax\b|\bactive optical\b|\bbreakout cable\b|\b(sfp|qsfp)\S*\s+(to|passive|copper)\b.*\bcable\b|\b(fib(er|re)|patch|ethernet|network|lc[-/ ]lc|mpo|cat ?[56]\w?)\b.*\bcables?\b")),
    (C.PDU, _rx(r"\bpdu\b|\bpower distribution unit\b")),
    (C.POWER_SUPPLY, _rx(r"\bpower suppl(y|ies)\b|\bpsus?\b|\b\d{3,4}\s?w\b.*\b(titanium|platinum|hot[- ]?plug|ac)\b")),
    (C.DRIVE, _rx(r"\b(ssd|hdd|nvme|hard drive|solid state|self[- ]encrypting|sed)\b(?!.*\b(backplane|cable|cage)\b)|\d\s?[gt]b\b.*\bm\.2\b|\bm\.2\b.*\d\s?[gt]b\b")),
    (C.HBA, _rx(r"\bhba\b|\bhost bus adapter\b|\b(16|32|64)\s?gb?\b.*\b(fc|fibre channel)\b.*\badapter\b")),
    (C.NIC, _rx(r"\bnics?\b|\baiom\b|\bnetwork (adapter|card|interface)\b|\bethernet\b.*\badapter\b|\bvirtual interface card\b|\bvic\s?\d{4}\w*|\bconnectx\b|\badapter\b.*\bq?sfp|\d+\s?gbe\b.*\badapter\b|\badapter\b.*\d+\s?gbe\b|(?=.*\d+\s?g(be|b/s|bps)?\b).*\b(ocp|m?lom)\b")),
    (C.GPU, _rx(r"^(?!.*\bcables?\b).*\bgpu\b|\b(nvidia|amd)\b.*\b(accelerator|h100|h200|l40s?|a100|b200|mi3\d\d)\b")),
    (C.CPU, _rx(r"\b(xeon|epyc)\b|\bintel\b.*\d\s?ghz|\bprocessors?\b.*(ghz|\bcores?\b|\d+c\b)|\bghz processor\b")),
    (C.MEMORY, _rx(r"\b(rdimm|lrdimm|mrdimm|dimm|ddr[45])\b|\bmemory\b.*\bgb\b|\d\s?gb\b.*\bmemory\b")),
)
RACK = _rx(r"\b(42|45|48|52)\s?u\b.*\b(rack|cabinet|enclosure)\b|\brack (enclosure|cabinet)\b")
DEPLOYMENT = _rx(
    r"\b(deployment|installation|integration|configuration|implementation|startup)\s+(service|services)\b|"
    r"\b(onsite|on-site|hardware|rack|factory)\s+(installation|deployment|integration)\b|\bdeploy(ment)?\b.*\bservice"
)
# Service wording that is never part of a device name, so it is tested before the device rules.
SERVICE = _rx(r"\b(24x7|7x24|8x5|9x5)\w*|\bhw svc\b|\bnext bus(iness)? day\b|\bnbd\b")
SUPPORT = _rx(r"\b(support|warranty|maintenance|smart ?net|tech care|complete care)\b|\b\d+[- ]?(years?|yrs?|hours?|hr)\b.*\bonsite (service|parts)\b")
STORAGE_LICENSE = _rx(r"\b(storage|array|snapshot|replication|data reduction)\b.*\b(licen[sc]e|subscription)\b")
# Support for software is listed, but the consistency check compares hardware support only.
SOFTWARE_SUPPORT = _rx(r"(?=.*\b(support|spt-maint|maintenance)\b).*(\bsoftware\b|\bsftwr\b|\bper (nvidia )?gpu\b)")
LICENSE = _rx(r"\blicen[sc]e\b|\bsubscription\b")
SOFTWARE = _rx(r"\bsoftware\b|\boperating system\b")
FLEET = _rx(r"\b(multi-server|fleet|infrastructure|systems?)\s+management\b")
NEGATED = _rx(r"^(no|none|without)\b(?!.*\bwith\b)|\bnot (included|required|selected|needed)\b")


def _category(item: LineItem) -> C:
    text = item.text
    if NEGATED.search(item.description):
        return C.EXCLUDED
    known = [vendors()[item.vendor]] if item.vendor else list(vendors().values())

    def is_(*kinds: str) -> bool:
        return any(v.matches(k, text) for v in known for k in kinds)

    if is_("deployment") or DEPLOYMENT.search(text):
        return C.DEPLOYMENT
    if SOFTWARE_SUPPORT.search(text):
        return C.SOFTWARE
    if is_("bmc_full", "bmc_partial"):
        return C.BMC_LICENSE
    if is_("fleet"):
        return C.MGMT_LICENSE
    if is_("storage_mgmt"):
        return C.STORAGE_LICENSE
    if is_("support_sku", "support_basic", "support_standard", "support_premium") or SERVICE.search(text):
        return C.SUPPORT
    if RACK.search(text) and not re.search(r"\bserver\b", text, re.I):
        return C.RACK
    if not PART_WORDS.search(item.description) and not PART_WORDS_FIRST.search(item.description.split(",")[0]):
        for kind, category in (("switch", C.SWITCH), ("storage", C.STORAGE), ("server", C.SERVER)):
            if is_(kind):
                return category
        for category, pattern in GENERIC_DEVICES:
            if pattern.search(item.description):
                return category
    if STORAGE_LICENSE.search(text):
        return C.STORAGE_LICENSE
    if LICENSE.search(text):
        return C.MGMT_LICENSE if FLEET.search(text) else C.SOFTWARE
    if IGNORED.search(text):
        return C.OTHER
    if SUPPORT.search(text):
        return C.SUPPORT
    for category, pattern in RULES:
        if pattern.search(text):
            # "US Power Cord" with no connector, length or rating only selects a region.
            if category is C.POWER_CORD and not re.search(r"\d", item.description):
                return C.OTHER
            return category
    # Some exports name the kind of part only in the option heading.
    if re.search(r"\bnetwork (cards?|adapters?)$", item.module, re.I) and _speeds(text):
        return C.NIC
    return C.SOFTWARE if SOFTWARE.search(text) else C.OTHER


ETHERNET = (1, 10, 25, 40, 50, 100, 200, 400, 800)
FORM_FACTORS = (  # used only when a line gives no numeric speed
    (r"\bqsfp-?dd\b", "400GbE"),
    (r"\bqsfp56\b", "200GbE"),
    (r"\bqsfp28\b", "100GbE"),
    (r"\bqsfp\+", "40GbE"),
    (r"\bsfp28\b", "25GbE"),
    (r"\bsfp\+", "10GbE"),
)


def _speeds(text: str) -> tuple[str, ...]:
    fc = re.findall(r"\b(16|32|64)\s?gb?(?:ps)?\b(?=.*\b(?:fc|fibre channel)\b)", text, re.I)
    if fc:
        return tuple(f"{n}Gb FC" for n in dict.fromkeys(fc))
    if re.search(r"\b1000\s?base", text, re.I):
        return ("1GbE",)
    found = {
        int(n)
        for group in re.findall(r"(\d+(?:/\d+)*)\s?(?:gbe|gbase|g(?:b(?:ps|/s)?)?)\b", text, re.I)
        for n in group.split("/")
        if int(n) in ETHERNET
    }
    if found:
        return tuple(f"{n}GbE" for n in sorted(found))
    return tuple(speed for pattern, speed in FORM_FACTORS if re.search(pattern, text, re.I))


SAME_DAY = _rx(r"\b4[- ]?(hours?|hrs?)\b|\b(24x7|7x24)x4\b")
WORDS = {"single": 1, "dual": 2, "two": 2, "quad": 4, "four": 4}


def _ports(text: str) -> int | None:
    if m := re.search(r"\b(\d+)[- ]?(?:port|p)\b", text, re.I):
        return int(m[1])
    if m := re.search(r"\b(single|dual|two|quad|four)[- ]?port\b", text, re.I):
        return WORDS[m[1].lower()]
    if m := re.search(r"\b([1248])\s?x\s?\d+(?:/\d+)*\s?g", text, re.I):
        return int(m[1])
    return None


def attributes(item: LineItem) -> None:
    """Fill in the attributes that the checks need for the item's category."""
    text = item.text
    if item.category in (C.NIC, C.HBA, C.CABLE, C.TRANSCEIVER):
        item.speeds = _speeds(text)
        item.copper = bool(re.search(r"\brj-?45\b|base-?t\b|\bcat ?[56]|\bcategory [56]", text, re.I))
        if item.category is C.CABLE:
            breakout = re.search(r"\bto\s+(\d)\s?x|\b(\d)\s?x\s?\d+\s?g", text, re.I)
            item.ports = int(breakout[1] or breakout[2]) if breakout else 1
        else:
            item.ports = _ports(text)
    elif item.category is C.POWER_SUPPLY:
        if m := re.search(r"\((\d)\s?\+\s?(\d)\)|\b(\d)\s?\+\s?(\d)\b", text):
            item.pack = sum(int(g) for g in m.groups() if g)
        elif re.search(r"\bdual\b", text, re.I):
            item.pack = 2
    elif item.category is C.POWER_CORD:
        if m := re.search(r"\bqty\s*(\d+)|\bx\s?(\d)\s*$", item.description, re.I):
            item.pack = int(m[1] or m[2])
    elif item.category is C.DRIVE:
        if m := re.search(r"\dtb\s?x\s?(\d+)|\bwith (\d) .*\bm\.2\b", text, re.I):
            item.pack = int(m[1] or m[2])
        item.sed = bool(re.search(r"\bsed\b|self[- ]encrypting|\bfips\b", text, re.I))
        if item.sed:
            non_fips = re.search(r"\bnon-?fips\b", text, re.I)
            item.fips = False if non_fips else True if re.search(r"\bfips\b", text, re.I) else None
    elif item.category is C.SUPPORT:
        item.support_level = _support_level(item)
        if m := re.search(r"\b(\d{1,2})\s?-?\s?(?:years?|yrs?|y)\b", text, re.I):
            item.term_years = int(m[1])
        elif m := re.search(r"\b(\d{2,3})\s?-?\s?(?:months?|mos?)\b", text, re.I):
            item.term_years = int(m[1]) // 12 or None
        elif item.term_months:
            item.term_years = item.term_months // 12 or None
        if SAME_DAY.search(text):
            item.response = "4 hours"
        elif re.search(r"\bnext bus(iness)? day\b|\bnbd\b", text, re.I):
            item.response = "next business day"
    elif item.category in DEVICES:
        if m := re.search(r"\b(\d{1,2})\s?U\b", text):
            item.rack_units = int(m[1])


def has_cma(item: LineItem) -> bool:
    """True for a cable management arm, and for a rail kit that says it includes one."""
    return item.category is C.CMA or (
        item.category is C.RAIL
        and bool(re.search(r"\b(cma|cable management arm)\b", item.text, re.I))
        and not re.search(r"\b(without|no|w/o)\b.*\b(cma|cable management)", item.text, re.I)
    )


def _support_level(item: LineItem) -> str | None:
    known = [vendors()[item.vendor]] if item.vendor else list(vendors().values())
    for level in ("premium", "standard", "basic"):
        if any(v.matches(f"support_{level}", item.text) for v in known):
            return level
    for level, pattern in (
        ("premium", r"\bpremium\b|\bmission critical\b"),
        ("standard", r"\b24x7|\b7x24|\b4[- ]?(hour|hr)\b"),
        ("basic", r"\bbasic\b|\bnbd\b|\bnext bus(iness)? day\b|\b[89]x5"),
    ):
        if re.search(pattern, item.text, re.I):
            return level
    return None


def classify(bom: Bom, quantity_basis: str = "total") -> None:
    named = {
        i.id: [k for k, v in vendors().items() if v.matches("detect", i.text)] for i in bom.items
    }
    votes = [keys[0] for keys in named.values() if len(keys) == 1]
    main = max(sorted(set(votes)), key=votes.count) if votes else None
    for item in bom.items:
        keys = named[item.id]
        item.vendor = keys[0] if len(keys) == 1 else (main if main in keys else None)
        item.category = _category(item)
        attributes(item)
    link_parents(bom)
    by_id = {i.id: i for i in bom.items}
    for item in bom.items:
        if not named[item.id]:
            parent = by_id.get(item.parent or "")
            item.vendor = (parent.vendor if parent else None) or main
    apply_quantity_basis(bom, quantity_basis)
    for device in bom.of(*DEVICES):  # many exports state the height only on the chassis or bezel line
        heights = {int(m[1]) for c in bom.children(device)
                   if re.search(r"chassis|bezel", c.description, re.I) and (m := re.search(r"\b(\d{1,2})\s?U\b", c.description))}
        if device.rack_units is None and len(heights) == 1:
            device.rack_units = heights.pop()
    if main is None:
        bom.notes.append(
            "The vendor could not be identified. Items were classified by their descriptions and every check was run."
        )
    describe_coverage(bom)


def describe_coverage(bom: Bom) -> None:
    """Say what the rules did not recognize, so that "not applicable" is never misread."""
    if not bom.of(*DEVICES):
        bom.notes.append(
            "No server, storage array or switch line was recognized. Checks that need one say \"not applicable\". "
            "If this BOM does contain devices, review it by hand."
        )
    if other := [i for i in bom.of(C.OTHER) if not IGNORED.search(i.text)]:
        rows = ", ".join(i.ref for i in other[:20]) + (" and more" if len(other) > 20 else "")
        bom.notes.append(f"{len(other)} of {len(bom.items)} lines did not match any checked category ({rows}).")


def link_parents(bom: Bom) -> None:
    """Component lines belong to the nearest device line above them on the same sheet."""
    device: LineItem | None = None
    for item in bom.items:
        if device and (item.sheet, item.section) != (device.sheet, device.section):
            device = None
        if item.category in DEVICES:
            device, item.parent = item, None
        elif item.category in (C.PDU, C.RACK):
            device, item.parent = None, None
        else:
            item.parent = device.id if device else None


def apply_quantity_basis(bom: Bom, basis: str) -> None:
    by_id = {i.id: i for i in bom.items}
    for item in bom.items:
        item.qty = (1 if item.listed_qty is None else item.listed_qty) * item.systems
        if basis == "per_system" and item.parent and not item.section:
            item.qty *= by_id[item.parent].qty


def vendor_name(item: LineItem) -> str:
    return vendors()[item.vendor].name if item.vendor else "Unidentified vendor"
