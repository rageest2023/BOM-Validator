import csv
import json
import runpy
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from pptx import Presentation

from bom_validator import checks
from bom_validator.agents import (
    bom_qa,
    bom_visualizer,
    line_reviewer,
    rfq_bom_validator,
    supply_chain_risk_advisor,
)
from bom_validator.classify import classify
from bom_validator.config import Settings
from bom_validator.llm import PROVIDERS, AgentError, Handoff, connect
from bom_validator.markings import find_marking
from bom_validator.models import Category, CustomerSafeInput, Document, Finding, Status
from bom_validator.orchestrator import NoReadableBom, Request, Upload, run
from bom_validator.readers import UnreadableFile, read_bom
from bom_validator.web import create_app

ROOT = Path(__file__).parent.parent
EXAMPLES = ROOT / "examples"
COMPUTE, STORAGE, RFQ = (EXAMPLES / n for n in ("example-compute-bom.xlsx", "example-storage-bom.csv", "example-rfq.docx"))


class FakeLLM:
    """Stands in for llm.LLM. `answers` maps an agent name to a function of its input."""

    def __init__(self, **answers):
        self.answers, self.calls, self.usage, self.name = answers, [], {}, "a stand-in"

    def ask(self, agent, instructions, data, schema):
        self.calls.append((agent, data))
        answer = self.answers.get(agent.replace(" ", "_"))
        if answer is None:
            raise AgentError(f"{agent}: not available")
        return schema.model_validate(answer(data) if callable(answer) else answer)


def make_bom(tmp_path, rows, name="bom.csv", basis="total"):
    path = tmp_path / name
    with path.open("w", newline="") as f:
        csv.writer(f).writerows([["Part Number", "Description", "Qty"], *rows])
    bom = read_bom(path, 1)
    classify(bom, basis)
    return bom


def load(path, index=1):
    bom = read_bom(path, index)
    classify(bom)
    return bom


def statuses(results, category):
    return {c.item: c.status for c in results if c.category.startswith(category)}


# Reading files


def test_reads_header_below_a_title_and_ignores_prices():
    bom = read_bom(COMPUTE, 1)
    assert len(bom.items) == 14
    assert (bom.items[0].sku, bom.items[0].qty, bom.items[0].ref) == ("EX-SRV-2U", 4, "row 4")


def test_finds_columns_by_content_without_a_header(tmp_path):
    path = tmp_path / "x.csv"
    path.write_text("1,AB-100,Rack server 2U with two sockets,4\n2,AB-200,Dual Port 25GbE Network Adapter,8\n3,AB-300,Power Cord C13 to C14,8\n4,AB-400,Bezel for the server,4\n")
    bom = read_bom(path, 1)
    assert [i.qty for i in bom.items] == [4, 8, 8, 4]
    assert bom.items[0].sku == "AB-100"


@pytest.mark.parametrize("name,content", [("a.xlsx", b"not a workbook"), ("a.xls", b"x"), ("a.csv", b""), ("a.csv", b"\x00\x01\x02")])
def test_unreadable_files_are_reported(tmp_path, name, content):
    (tmp_path / name).write_bytes(content)
    with pytest.raises(UnreadableFile):
        read_bom(tmp_path / name, 1)


def test_product_quantity_applies_to_the_options_below_it(tmp_path):
    path = tmp_path / "x.csv"
    with path.open("w", newline="") as f:
        csv.writer(f).writerows([
            ["Product Name", "Product Qty", "Module", "Option ID", "Option Description", "SKU", "Option Qty"],
            ["Example server", 3, "", "", "", "", ""],
            ["", "", "Base", "A1", "PowerEdge R760 Server", "111-AAAA", 1],
            ["", "", "Power Supply", "B1", "Dual, Hot-Plug, Redundant Power Supply (1+1), 1400W", "111-BBBB", 1],
            ["", "", "Power Cords", "C1", "C13 to C14, PDU Style, 2m Power Cord", "111-CCCC", 2],
            ["", "", "Regulatory", "D1", "PowerEdge R760 CE Marking", "111-DDDD", 1],
            ["Example switch", 2, "", "", "", "", ""],
            ["", "", "Base", "A2", "S5232F-ON Networking Switch 32x100GbE", "222-AAAA", 1],
        ])
    bom = load(path)
    assert [(i.category.value, i.qty) for i in bom.items] == [
        ("server", 3), ("power_supply", 3), ("power_cord", 6), ("other", 3), ("switch", 2)]
    assert bom.items[4].parent is None
    results = statuses(checks.validate(bom), "2")
    assert results["Power cords"] is Status.PASS
    assert results["Power supply count not stated"] is Status.FLAG


@pytest.fixture
def pdf_quote(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    x = (26, 80, 165, 390, 440, 500, 560)
    pages = [[
        ("1.0", "UCSC-EXAMPLE-1", "UCS C220 M8 Rack Server 1U", "---", "84", "N/A", "10"),
        ("1.0.1", "CON-SNBD-EXAMPLE", "NEXT BUS DAY UCS C220 M8 Rack", "36", "N/A", "N/A", "10"),
        ("1.1", "EX-PSU-1", "1200W AC Power Supply for Rack Servers", "---", "84", "N/A", "20"),
        ("1.2", "EX-CORD-1", "Cabinet Jumper Power Cord, C13-C14", "---", "84", "N/A", "20"),
    ], [
        ("2.0", "EX-PSU-1=", "1200W AC Power Supply for Rack Servers", "---", "84", "N/A", "2"),
        ("3.0", "EX-SFP-T", "1000BASE-T SFP transceiver for Category 5", "---", "17", "N/A", "12"),
    ]]
    canvas = Canvas(str(tmp_path / "quote.pdf"), pagesize=(612, 792))
    for rows in pages:
        canvas.setFont("Helvetica", 7)
        canvas.drawString(26, 740, "Price Estimate. For Federal Government: Yes")
        for at, text in zip(x, ("Line Number", "Part Number", "Description", "Service", "Lead Time", "Pricing", "Qty"), strict=True):
            canvas.drawString(at, 700, text)
        canvas.drawString(390, 693, "Duration")
        canvas.drawString(440, 693, "(Days)")
        canvas.drawString(390, 686, "(Months)")
        for n, row in enumerate(rows):
            for at, text in zip(x, row, strict=True):
                canvas.drawString(at, 670 - 12 * n, text)
        canvas.showPage()
    canvas.save()
    return tmp_path / "quote.pdf"


def test_reads_a_numbered_pdf_quote(pdf_quote):
    bom = load(pdf_quote)
    assert [(i.ref, i.category.value, i.qty) for i in bom.items] == [
        ("line 1.0", "server", 10), ("line 1.0.1", "support", 10), ("line 1.1", "power_supply", 20),
        ("line 1.2", "power_cord", 20), ("line 2.0", "power_supply", 2), ("line 3.0", "transceiver", 12)]
    assert bom.items[1].term_years == 3
    assert bom.items[5].speeds == ("1GbE",)
    results = checks.validate(bom)
    cords = next(r for r in results if r.item == "Power cords")
    assert cords.status is Status.PASS and "2 spare" in cords.details
    assert statuses(results, "4")["Data-at-rest encryption"] is Status.FLAG


def test_multi_speed_adapters_share_one_connectivity_row(tmp_path):
    bom = make_bom(tmp_path, [
        ["N1", "Quad Port 10/25GbE SFP28 Adapter", 2], ["T1", "SFP+ SR Optic, 10GbE", 3],
        ["N2", "Dual Port 10GbE Base-T Adapter", 1],
        ["D1", "M.2 boot card with 2 M.2 960GB SSD", 2]])
    facts = bom_visualizer.build_facts([bom])
    assert facts["network"] == [
        {"speed": "10GbE/25GbE", "ports": 8, "links": 3}, {"speed": "10GbE copper (RJ45)", "ports": 2, "links": 0}]
    assert facts["totals"]["Drives"] == 4


def test_a_confidential_page_footer_is_a_marking():
    footer = "Example Systems, Inc. - Confidential and Proprietary Page 1 A long company slogan follows the page number"
    assert find_marking(Document("quote.pdf", [("page 1", footer)]))


# Classification


@pytest.mark.parametrize("text,category", [
    ("All-flash Storage Array 2U, dual controller", "storage"),
    ("PowerEdge R760 Server", "server"),
    ("PowerEdge R760 Motherboard with Broadcom LOM", "other"),
    ("PowerEdge R760 Shipping", "other"),
    ("UCS C240 M7 Rack Server", "server"),
    ("ProLiant DL380 Gen11", "server"),
    ("ThinkSystem SR650 V3", "server"),
    ("SYS-221H-TN24R", "server"),
    ("iDRAC9 Enterprise", "bmc_license"),
    ("ProDeploy Plus for servers", "deployment_service"),
    ("Tech Care Essential 5 year", "support"),
    ("No Bezel", "excluded"),
    ("Cable Management Arm 2U", "cma"),
    ("Power Cord C13 to C14 2m", "power_cord"),
    ("100GbE QSFP28 to 4xSFP28 Breakout DAC Cable", "cable"),
    ("Rack PDU 32A 0U", "pdu"),
    ("CX LEVEL 1 24X7X4 UCS C240M7 Rack", "support"),
    ("HPE 5Y TC Critical DL380 Gen11 HW SVC", "support"),
    ("ThinkSystem SR650 V3 - 3yr Warranty", "server"),
    ("AOC-S25G 2-port 25GbE SFP28 AIOM", "nic"),
    ("25GBASE-CU SFP28 Cable 3 Meter", "cable"),
])  # fmt: skip
def test_categories(tmp_path, text, category):
    assert make_bom(tmp_path, [["X1", text, 1]]).items[0].category == category


VENDORS = {
    # vendor: (server, license that qualifies, license that does not, top support)
    "Dell": ("PowerEdge R760 Server", "iDRAC9 Enterprise", "iDRAC9 Express", "ProSupport Plus 5 Year"),
    "HPE": ("HPE ProLiant DL380 Gen11", "HPE iLO Advanced license", "HPE iLO Standard", "HPE Tech Care Critical 5 Year"),
    "Lenovo": ("ThinkSystem SR650 V3", "XCC2 Platinum", "XCC2 Standard", "Lenovo Premier Support Plus 5 Year"),
    "Supermicro": ("Supermicro SYS-221H-TN24R", "SFT-OOB-LIC out-of-band license", None, "Supermicro Mission Critical onsite service 5 Year"),
}


@pytest.mark.parametrize("vendor", VENDORS)
def test_each_vendors_remote_management_license(tmp_path, vendor):
    server, good, bad, top = VENDORS[vendor]
    ok = make_bom(tmp_path, [["S", server, 2], ["L", good, 2], ["P", top, 2]])
    results = statuses(checks.validate(ok), "6")
    assert next(s for i, s in results.items() if i.startswith(vendor)) is Status.PASS
    assert ok.of(Category.SUPPORT)[0].support_level == "premium"
    none = make_bom(tmp_path, [["S", server, 2]])
    assert next(s for i, s in statuses(checks.validate(none), "6").items() if i.startswith(vendor)) is Status.MISSING
    if bad:
        low = make_bom(tmp_path, [["S", server, 2], ["L", bad, 2]])
        assert next(s for i, s in statuses(checks.validate(low), "6").items() if i.startswith(vendor)) is Status.FLAG


def test_cisco_needs_no_separate_controller_license(tmp_path):
    bom = make_bom(tmp_path, [["S", "Cisco UCS C240 M7 Rack Server", 1]])
    assert statuses(checks.validate(bom), "6")["Cisco IMC license"] is Status.PASS


# The seven checks


def test_compute_example():
    results = checks.validate(load(COMPUTE))
    assert statuses(results, "1") == {"25GbE connectivity": Status.FLAG}
    assert statuses(results, "2") == {"Power cords": Status.FLAG}
    assert statuses(results, "3") == {"Deployment services": Status.MISSING}
    assert statuses(results, "4") == {"SED advisory": Status.FLAG}
    assert statuses(results, "5")["Rack rails"] is Status.PASS
    support = next(c for c in results if c.item == "Support level")
    assert support.status is Status.FLAG and "higher level than switch" in support.details


def test_storage_example_is_recognized():
    results = checks.validate(load(STORAGE), "Retail bank")
    assert statuses(results, "5") == {"Rack rails": Status.PASS, "Bezels": Status.PASS, "Cable management arms": Status.FLAG}
    assert statuses(results, "6") == {"Storage management": Status.FLAG}
    assert statuses(results, "4") == {"Data-at-rest encryption": Status.FLAG}


def test_cable_at_the_wrong_speed_does_not_count(tmp_path):
    bom = make_bom(tmp_path, [["N", "Dual Port 25GbE SFP28 Network Adapter", 1], ["C", "10GbE SFP+ DAC Cable", 2]])
    assert statuses(checks.validate(bom), "1")["25GbE connectivity"] is Status.FLAG


def test_breakout_cable_covers_four_ports(tmp_path):
    bom = make_bom(tmp_path, [["N", "Dual Port 25GbE Network Adapter", 2], ["C", "100GbE QSFP28 to 4x25GbE SFP28 Breakout DAC Cable", 1]])
    assert statuses(checks.validate(bom), "1")["25GbE connectivity"] is Status.PASS


def test_redundant_power_and_per_system_quantities(tmp_path):
    rows = [["S", "Rack Server 2U", 3], ["P", "Power Supply 1400W Redundant (1+1)", 1], ["C", "Power Cord C13 to C14", 2]]
    assert statuses(checks.validate(make_bom(tmp_path, rows, basis="per_system")), "2") == {"Power cords": Status.PASS}
    assert make_bom(tmp_path, rows, basis="per_system").total(Category.POWER_CORD) == 6


def test_empty_bom_says_nothing_was_recognized(tmp_path):
    bom = make_bom(tmp_path, [["A", "Mystery item", 1]])
    assert any("No server, storage array or switch" in n for n in bom.notes)


def test_rail_kit_with_an_arm_counts_for_both(tmp_path):
    rows = [["S", "Rack Server 2U", 2], ["R", "Sliding Rails With Cable Management Arm", 2]]
    results = statuses(checks.validate(make_bom(tmp_path, rows)), "5")
    assert results["Rack rails"] is Status.PASS and results["Cable management arms"] is Status.PASS


def test_included_warranty_does_not_clash_with_the_service(tmp_path):
    rows = [["S", "PowerEdge R760 Server", 1], ["A", "ProSupport Plus, 60 Months", 1], ["B", "Hardware Limited Warranty, 36 Months", 1]]
    results = statuses(checks.validate(make_bom(tmp_path, rows)), "7")
    assert set(results.values()) == {Status.PASS}


def test_term_from_a_duration_column(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("Part Number,Description,Service Duration (Months),Qty\nUCSC-C240,UCS C240M7 Rack,---,1\nCON-L1,24X7X4 UCS C240M7 Rack,36,1\n")
    assert load(path).of(Category.SUPPORT)[0].term_years == 3


# The line review


def test_line_review_can_fix_a_category_but_not_a_quantity(tmp_path):
    bom = make_bom(tmp_path, [["A", "Mystery item", 3], ["R", "Rail Kit", 3]])
    fix = {"line_id": "B1-L1", "category": "server", "speeds": None, "ports": None, "support_level": None, "term_years": None, "reason": "It is a server."}
    line_reviewer.run(FakeLLM(BOM_line_review={"corrections": [fix, {**fix, "line_id": "B9-L9"}]}), bom, "total")
    assert (bom.items[0].category, bom.items[0].qty, bom.items[1].parent) == ("server", 3, "B1-L1")
    assert sum("language model corrected" in n for n in bom.notes) == 1


# Visualization and QA


@pytest.fixture
def safe():
    return CustomerSafeInput([load(COMPUTE), load(STORAGE, 2)], "Private cloud")


def edit(html, change):
    model = bom_visualizer.extract(html)
    change(model)
    return bom_visualizer.render(model)


def test_default_page_passes_qa(safe):
    assert bom_qa.run(safe, bom_visualizer.run(safe), 1).decision == "PASS"


@pytest.mark.parametrize("change", [
    lambda m: m["inventory"].pop(),
    lambda m: m["inventory"][0].update(qty=99),
    lambda m: m["devices"][0].update(qty=99),
    lambda m: m["racks"][0].pop(),
    lambda m: m.update(summary="Ships with 77 servers."),
    lambda m: m.update(summary="Some parts have a long lead time."),
    lambda m: m.update(title=""),
])  # fmt: skip
def test_qa_catches_wrong_pages(safe, change):
    assert bom_qa.run(safe, edit(bom_visualizer.run(safe), change), 1).decision == "REWORK_REQUIRED"


def test_qa_rejects_a_changed_template_and_a_broken_page(safe):
    html = bom_visualizer.run(safe)
    assert not bom_qa.run(safe, html.replace("</body>", "<script>x()</script></body>"), 1).approved
    assert bom_qa.run(safe, "<html></html>", 1).decision == "REJECTED"


def test_bom_text_cannot_inject_markup(tmp_path):
    bom = make_bom(tmp_path, [["A", "Rack Server 2U </script><script>alert(1)</script>", 1]])
    html = bom_visualizer.run(CustomerSafeInput([bom]))
    assert "<script>alert" not in html
    assert bom_visualizer.extract(html)["inventory"][0]["description"].endswith("<script>alert(1)</script>")


def test_racks_never_overlap_or_overflow():
    devices = [{"id": k, "kind": k, "units": u, "qty": q} for k, u, q in (("server", 2, 50), ("storage", 5, 3), ("switch", None, 4))]
    racks = bom_visualizer.lay_out_racks(devices)
    assert sum(len(r) for r in racks) == 57
    for rack in racks:
        used = [u for p in rack for u in range(p["bottom"], p["bottom"] + p["units"])]
        assert len(used) == len(set(used)) and min(used) >= 1 and max(used) <= 42


# RFQ BOM Validator


def test_claims_without_proof_are_not_accepted():
    boms, document = [load(COMPUTE)], Document("r.txt", [("line 1", "Servers must have 1 TB of memory. Two GPUs are required.")])
    row = {"location": "line 1", "requirement_quote": "Servers must have 1 TB of memory.", "status": "COMPLIANT",
           "evidence_line_ids": ["B1-L3"], "explanation": "16 x 64 GB per server.", "action": ""}
    model = FakeLLM(RFQ_BOM_Validator={"requirements": [
        row, {**row, "requirement_quote": "Two GPUs are required.", "evidence_line_ids": ["B1-L999"]}, {**row, "requirement_quote": "Invented text."}]})
    report = rfq_bom_validator.run(boms, document, "", "RFQ", model)
    assert [r.status for r in report.results] == ["COMPLIANT", "CANNOT DETERMINE"]
    assert "1 requirements were dropped" in report.notes[0]


def test_offline_comparison_judges_nothing():
    report = rfq_bom_validator.run([load(COMPUTE)], Document("r.txt", [("line 1", "Each server must have 1 TB of memory.")]), "", "RFQ")
    assert [r.status for r in report.results] == ["NEEDS REVIEW"]


# Supply Chain Risk Advisor


HEADER = "part_number,vendor,status,replacement,regions,publication,published,link,note\n"


def test_advisor_reports_only_matching_part_and_region(tmp_path):
    (tmp_path / "a.csv").write_text(HEADER + "EX-NIC-25,,Extended lead time,,Germany,Bulletin 1,2026-12-01,,\nEX-MEM-64,,Constrained,,Japan,Bulletin 2,2026-12-01,,\n")
    result = supply_chain_risk_advisor.run([load(COMPUTE)], "Germany", "", tmp_path)
    assert [f.sku for f in result.findings] == ["EX-NIC-25"]
    assert (result.state, result.assessed, result.total) == ("partial", 1, 14)


@pytest.mark.parametrize("region", ["", "Global", "tbd"])
def test_advisor_blocks_on_a_broad_region(tmp_path, region):
    assert supply_chain_risk_advisor.run([load(COMPUTE)], region, "", tmp_path).state == "blocked"


def test_advisor_blocks_without_sources(tmp_path):
    assert supply_chain_risk_advisor.run([load(COMPUTE)], "Germany", "", tmp_path / "none").state == "blocked"


def test_advisor_drops_findings_the_bulletin_does_not_support(tmp_path):
    (tmp_path / "b.txt").write_text("In Germany, part EX-NIC-25 has an extended lead time.")
    good = {"line_id": "B1-L5", "status": "extended lead time", "replacement": "", "regions": "Germany", "published": "", "link": "",
            "quote": "part EX-NIC-25 has an extended lead time"}
    model = FakeLLM(Supply_Chain_Risk_Advisor={"findings": [good, {**good, "quote": "EX-NIC-25 is discontinued"}, {**good, "replacement": "EX-NIC-99"}]})
    result = supply_chain_risk_advisor.run([load(COMPUTE)], "Germany", "", tmp_path, model)
    assert len(result.findings) == 1 and any("2 findings" in g for g in result.gaps)


# Whole runs


def request(**changes):
    return Request(**{"boms": [Upload.of(COMPUTE), Upload.of(STORAGE)], "region": "Germany", **changes})


def test_full_run_offline_keeps_internal_findings_out_of_customer_files(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "a.csv").write_text(HEADER + "EX-NIC-25,,ZEBRASTATUS,ZEBRAPART,Germany,ZEBRABULLETIN,2026-12-01,,\n")
    result = run(request(compare=True, requirements=Upload.of(RFQ), visualize=True, present=True), Settings(sources_dir=sources), tmp_path / "out")
    report = (tmp_path / "out/internal/report.md").read_text()
    order = ["BOM Validation Report", "Cross-BOM Summary", "Supply Chain Availability", "BOM-to-RFQ Compliance Report", "Customer files"]
    assert sorted(order, key=report.index) == order
    assert "ZEBRAPART" in report
    slides = " ".join(s.text_frame.text for slide in Presentation(str(result.pptx)).slides for s in slide.shapes if s.has_text_frame)
    for text in (result.html.read_text(), slides):
        assert "ZEBRA" not in text and "NEEDS REVIEW" not in text and "GPUs for inference" not in text
    rows = [r for slide in Presentation(str(result.pptx)).slides for s in slide.shapes if s.has_table for r in list(s.table.rows)[1:]]
    assert len(rows) >= 24


BAD = {"title": "Private cloud", "subtitle": "", "summary": "It has 999 servers.", "highlights": [], "device_roles": []}


def test_rework_then_approval(tmp_path):
    model = FakeLLM(BOM_line_review={"corrections": []}, BOM_QA={"findings": []},
                        BOM_Visualizer=lambda d: {**BAD, "summary": "It has 4 servers."} if "fix_these_findings" in d else BAD)
    result = run(request(visualize=True), Settings(sources_dir=tmp_path), tmp_path / "out", model)
    assert [q.decision for q in result.qa] == ["REWORK_REQUIRED", "PASS"]


def test_three_failures_leave_a_draft_and_no_presentation(tmp_path):
    model = FakeLLM(BOM_line_review={"corrections": []}, BOM_QA={"findings": []}, BOM_Visualizer=BAD)
    result = run(request(visualize=True, present=True), Settings(sources_dir=tmp_path), tmp_path / "out", model)
    assert len(result.qa) == 3 and result.pptx is None
    assert result.html.name == "DRAFT-visualization.html" and not list((tmp_path / "out/customer").iterdir())
    assert "did not pass QA after 3 rounds" in (tmp_path / "out/internal/report.md").read_text()


def test_customer_agents_never_receive_the_requirements_or_sources(tmp_path):
    model = FakeLLM(BOM_line_review={"corrections": []}, BOM_QA={"findings": []}, BOM_Visualizer={**BAD, "summary": "A private cloud."},
                        RFQ_BOM_Validator={"requirements": []}, HTML_to_PPTX_Converter={"slides": [{"key": "overview", "title": "Has 999 servers", "takeaway": ""}]})
    notes = tmp_path / "notes.txt"
    notes.write_text("SUPPORTNOTE")
    result = run(request(compare=True, requirements=Upload.of(RFQ), visualize=True, present=True, supporting=[Upload.of(notes)]),
                 Settings(sources_dir=tmp_path / "none"), tmp_path / "out", model)
    seen = {agent: json.dumps(data) for agent, data in model.calls}
    for agent in ("BOM Visualizer", "BOM QA", "HTML to PPTX Converter"):
        assert "GPUs for inference" not in seen[agent] and "SUPPORTNOTE" in seen[agent]
    assert "SUPPORTNOTE" not in seen["RFQ BOM Validator"] + seen["BOM line review"]
    assert "standard title" in result.presentation_note


def test_marked_files_are_not_sent_to_the_model(tmp_path):
    marked = tmp_path / "bom.csv"
    marked.write_text("CONFIDENTIAL,,\nPart Number,Description,Qty\nA1,Rack Server 2U,1\n")
    model = FakeLLM(BOM_line_review={"corrections": []})
    result = run(Request([Upload.of(marked)], "Germany"), Settings(sources_dir=tmp_path / "none"), tmp_path / "a", model)
    assert not model.calls and result.markings and not result.llm_name
    run(Request([Upload.of(marked)], "Germany", allow_marked=True), Settings(sources_dir=tmp_path / "none"), tmp_path / "b", model)
    assert model.calls


def test_one_bad_bom_does_not_stop_the_run(tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"x")
    result = run(Request([Upload.of(bad), Upload.of(COMPUTE)], "Germany"), Settings(sources_dir=tmp_path), tmp_path / "out")
    assert [b.index for b in result.boms] == [2] and "bad.xlsx" in result.notes[0]
    with pytest.raises(NoReadableBom):
        run(Request([Upload.of(bad)], "Germany"), Settings(sources_dir=tmp_path), tmp_path / "out2")


# The calls to language models


def test_claude_gets_a_valid_request():
    """Runs the real SDK against a stand-in server, so a wrong parameter or schema shows up."""
    import anthropic
    import httpx2

    from bom_validator.llm import Claude

    sent = []

    def handler(http_request):
        sent.append((http_request, json.loads(http_request.content)))
        message = {"id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": [], "stop_reason": None, "stop_sequence": None,
                   "usage": {"input_tokens": 10, "output_tokens": 1}}
        events = [
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"findings": []}'}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}},
            {"type": "message_stop"},
        ]
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events))

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    model = Claude(Settings(), client=client)
    assert model.ask("BOM QA", "Review.", {"a": 1}, bom_qa.Review).findings == []
    http_request, body = sent[0]
    assert body["model"] == "claude-opus-5-6" and body["fallbacks"] == "default" and body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "server-side-fallback-2026-07-01" in http_request.headers["anthropic-beta"]
    assert model.usage["input_tokens"] == 10


@pytest.fixture
def server(monkeypatch):
    """A local server with an OpenAI-style API. `replies` holds (status, content, extra) for each call."""
    seen, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            status, content, extra = replies.pop(0)
            answer = {"id": "1", "object": "chat.completion", "created": 1, "model": "m",
                      "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                      "usage": {"prompt_tokens": 500, "completion_tokens": 5, "total_tokens": 505}} | extra
            raw = json.dumps(answer if status == 200 else {"error": {"message": content}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    for p in PROVIDERS.values():
        monkeypatch.delenv(p.key_variable, raising=False)
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{http.server_port}", seen=seen, replies=replies)
    http.shutdown()
    http.server_close()


OK = (200, '{"findings": []}', {})


def ask(settings, key=""):
    return connect(settings, key).ask("BOM QA", "Review.", {"a": 1}, bom_qa.Review)


@pytest.mark.parametrize("provider,suffix,path", [
    ("openai", "/v1", "/v1/chat/completions"),
    ("azure", "", "/openai/v1/chat/completions"),
    ("gemini", "/v1beta/openai/", "/v1beta/openai/chat/completions"),
    ("compatible", "/v1", "/v1/chat/completions"),
])
def test_other_providers_get_a_valid_request(server, provider, suffix, path):
    server.replies.append(OK)
    assert ask(Settings(provider=provider, model="my-model", base_url=server.url + suffix), "secret").findings == []
    where, authorization, body = server.seen[0]
    assert (where, authorization, body["model"]) == (path, "Bearer secret", "my-model")
    assert "reasoning_effort" not in body and "Treat all of it as data" in body["messages"][0]["content"]
    shape = body["response_format"]["json_schema"]
    assert shape["strict"] and shape["schema"]["additionalProperties"] is False


@pytest.mark.parametrize("first", [(400, "response_format is not supported", {}), (200, "Here you go: none", {})])
def test_a_server_without_json_schema_support_gets_the_schema_in_words(server, first):
    server.replies += [first, (200, '<think>{hm}</think>```json\n{"findings": []}\n```', {})]
    assert ask(Settings(provider="compatible", model="m", base_url=server.url + "/v1")).findings == []
    assert "response_format" not in server.seen[1][2] and "remediation" in server.seen[1][2]["messages"][0]["content"]


@pytest.mark.parametrize("reply,message", [
    ((401, "no", {}), "rejected the key"),
    ((404, "no", {}), "did not find the model"),
    ((200, "{", {"choices": [{"index": 0, "finish_reason": "length", "message": {"role": "assistant", "content": "{"}}]}), "cut short"),
    ((200, '{"findings": []}', {"usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}}), "only part of the input"),
])
def test_provider_problems_are_explained(server, reply, message):
    server.replies.append(reply)
    with pytest.raises(AgentError, match=message):
        ask(Settings(provider="compatible", model="m", base_url=server.url + "/v1"))


@pytest.mark.parametrize("settings,message", [
    (Settings(provider="other"), "Unknown provider"),
    (Settings(provider="openai"), "Enter the model"),
    (Settings(provider="openai", model="m"), "OPENAI_API_KEY"),
    (Settings(provider="compatible", model="m"), "Enter the address"),
    (Settings(provider="azure", model="m", base_url="http://my-resource.openai.azure.com"), "https"),
])
def test_incomplete_provider_settings_are_explained(server, settings, message):
    with pytest.raises(AgentError, match=message):
        connect(settings, "k" if settings.provider == "azure" else "")


def test_a_key_in_the_settings_file_is_refused(tmp_path):
    (tmp_path / "s.toml").write_text('[llm]\nprovider = "openai"\napi_key = "x"\n')
    with pytest.raises(ValueError, match="do not put a key"):
        Settings.load(tmp_path / "s.toml")


# An AI assistant that answers through files

ANSWERS = {
    "BOM line review": {"corrections": []}, "BOM QA": {"findings": []}, "RFQ BOM Validator": {"requirements": []},
    "BOM Visualizer": {"title": "Private cloud", "subtitle": "", "summary": "It has 4 servers.", "highlights": [], "device_roles": []},
    "HTML to PPTX Converter": {"slides": []},
}


def test_an_assistant_can_answer_the_agents_through_files(tmp_path):
    seen = []
    for _ in range(8):
        model = Handoff(tmp_path / "work")
        result = run(request(visualize=True, present=True, compare=True, requirements=Upload.of(RFQ)),
                     Settings(sources_dir=tmp_path / "none"), tmp_path / "out", model)
        if not model.pending:
            break
        names = set()
        for name in model.pending:
            question = json.loads((tmp_path / "work/requests" / name).read_text())
            names.add(question["agent"])
            (tmp_path / "work/answers" / name).write_text(json.dumps(ANSWERS[question["agent"]]))
        seen.append(names)
    assert seen == [{"BOM line review"}, {"BOM Visualizer", "RFQ BOM Validator"}, {"BOM QA"}, {"HTML to PPTX Converter"}]
    assert result.pptx and result.requirements and [q.decision for q in result.qa] == ["PASS"]


def test_an_answer_that_does_not_fit_is_asked_again(tmp_path):
    for expected in ("", "findings"):
        model = Handoff(tmp_path)
        with pytest.raises(AgentError):
            model.ask("BOM QA", "Review.", {}, bom_qa.Review)
        (name, problem), = model.pending.items()
        assert expected in problem
        (tmp_path / "answers" / name).write_text("{}")


# The files for AI platforms


def test_platform_files_are_up_to_date():
    build = runpy.run_path(str(ROOT / "tools/build_platforms.py"))
    message = "run: python tools/build_platforms.py"
    text = (ROOT / "platforms/bom-validator-instructions.md").read_bytes()
    assert text == build["instructions"](), message
    assert (ROOT / "platforms/bom-validator-skill.zip").read_bytes() == build["skill"](), message
    assert len(text.decode()) < 40_000  # the limit of a Serval skill


def test_skill_runs_with_only_the_packages_of_an_ai_sandbox(tmp_path):
    """The Glean sandbox lists openpyxl, python-docx and python-pptx, but not the other packages."""
    with zipfile.ZipFile(ROOT / "platforms/bom-validator-skill.zip") as z:
        z.extractall(tmp_path)
    blocked = "anthropic openai pydantic flask jinja2 pdfplumber pypdf".split()
    script = tmp_path / "bom-validator/scripts/validate.py"
    options = ["run", str(COMPUTE), "--region", "Germany", "--rfq", str(RFQ), "--present", "--output", "out", "--handoff", "work"]
    code = (f"import runpy, sys\nsys.modules.update(dict.fromkeys({blocked}))\n"
            f"sys.argv = {['validate.py', *options]}\nrunpy.run_path({str(script)!r}, run_name='__main__')")
    for _ in range(6):
        done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
        if "NOT FINISHED" not in done.stdout:
            break
        for path in (tmp_path / "work/requests").glob("*.json"):
            (tmp_path / "work/answers" / path.name).write_text(json.dumps(ANSWERS[json.loads(path.read_text())["agent"]]))
    assert "NOT FINISHED" not in done.stdout and "customer-presentation.pptx" in done.stdout


# The form


def test_form_runs_a_request_and_serves_the_files(tmp_path):
    app = create_app(Settings(sources_dir=tmp_path / "none"), tmp_path / "out")
    client = app.test_client()
    assert "Compare BOM against RFQ" in client.get("/").text
    assert client.post("/runs", data={"region": ""}).status_code == 400
    assert client.post("/runs", data={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403
    with COMPUTE.open("rb") as f:
        where = client.post("/runs", data={"region": "Germany", "visualize": "yes", "bom1": (f, "My BOM.xlsx")}).headers["Location"]
    page = SimpleNamespace(text="Working")
    for _ in range(200):
        page = client.get(where)
        if "Working" not in page.text:
            break
        __import__("time").sleep(0.05)
    assert "Internal report" in page.text and "Interactive visualization" in page.text
    assert "My BOM.xlsx" in client.get(where + "/report.html").text
    assert client.get(where + "/run.json").status_code == 404


def test_form_uses_the_provider_and_key_for_one_run(tmp_path, server):
    server.replies += [(200, '{"corrections": []}', {})] * 2
    client = create_app(Settings(sources_dir=tmp_path / "none"), tmp_path / "out").test_client()
    with COMPUTE.open("rb") as f:
        where = client.post("/runs", data={"region": "Germany", "bom1": (f, "a.xlsx"), "use_llm": "yes", "provider": "compatible",
                                           "model": "m", "base_url": server.url + "/v1", "api_key": "secret-key"}).headers["Location"]
    for _ in range(200):
        if "Working" not in (page := client.get(where)).text:
            break
        __import__("time").sleep(0.05)
    assert server.seen[0][1] == "Bearer secret-key"
    report = client.get(where + "/report.html").text
    assert "OpenAI-compatible server (m)" in report
    assert not any("secret-key" in t for t in (page.text, report, client.get("/").text, *(p.read_text() for p in tmp_path.rglob("*.json"))))


def test_findings_schema_round_trip():
    assert Finding.model_validate({"severity": "minor", "location": "a", "problem": "b", "remediation": "c"})
