# Pre-sales BOM Validator

A multi-agent system that helps pre-sales solution architects check a data center bill of materials (BOM) before it goes to a customer. It works with BOMs from Dell, Cisco, HPE, Lenovo, Supermicro and other vendors.

Upload one to ten BOMs (Excel, CSV or PDF quotes) and get:

- a validation report covering cabling, power, deployment services, self-encrypting drives, rack accessories, licensing and support
- an internal supply-chain advisory, based on sources that your organization accepts
- a comparison with the customer's RFQ
- an interactive HTML page that shows the racks, devices and parts
- a PowerPoint presentation, and a PDF of it, to share with the customer

This is an independent project. It is not affiliated with or endorsed by any vendor it names.

## Get started

You need Python 3.11 or later. Install [LibreOffice](https://www.libreoffice.org/) too if you want the PDF.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
ant auth login                   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
bom-validator serve
```

Open <http://127.0.0.1:8080> and fill in the form. The form is available only on your own computer.

To try it without an API account, use the fictional files in `examples/`:

```bash
bom-validator run examples/example-compute-bom.xlsx examples/example-storage-bom.csv \
  --region Germany --context "Retail bank private cloud" \
  --rfq examples/example-rfq.docx --present --offline
```

Each run gets its own folder under `output/`. The `internal` folder is for you only. The `customer` folder holds the files to share.

## The agents

```mermaid
flowchart TD
    F[BOMs, RFQ, supporting documents] --> O[Orchestrator]
    O --> C[Seven-category validation]
    O --> S[Supply Chain Risk Advisor]
    O --> R[RFQ BOM Validator]
    O --> V[BOM Visualizer]
    V --> Q[BOM QA]
    Q -- rework, up to 3 rounds --> V
    Q -- approved --> P[HTML to PPTX Converter]
    C & S & R --> I[Internal report]
    Q --> H[Customer HTML]
    P --> K[Customer PPTX and PDF]
```

| Agent | What it does | What code checks |
| --- | --- | --- |
| Orchestrator | Reads the files, runs the seven checks, starts the sub-agents in parallel and assembles the report. Claude may correct how a line was classified, and every correction is listed. | The checks are fixed rules. Claude cannot change a quantity or set a status. |
| BOM Visualizer | Builds the interactive page. Claude writes the title, summary, highlights and device roles. | Models, quantities and specifications are copied from the BOM. |
| BOM QA | Compares the page with the BOM. Claude reviews the wording. | Every line, quantity and number. A critical or major finding always means rework. |
| HTML to PPTX Converter | Builds the slides from the approved page. Claude writes slide titles and takeaways. | Text with an unknown number or internal wording is replaced. |
| RFQ BOM Validator | Finds each requirement, gives it a status and cites BOM lines. | Each requirement must be quoted from the file, and each cited line must exist. |
| Supply Chain Risk Advisor | Reports what your accepted sources say about the parts. Claude reads prose bulletins. | The bulletin must contain the quote and the part number. |

The visualization and presentation agents never receive the validation results, the supply-chain advisory or the RFQ.

The agents follow [docs/guidelines.md](docs/guidelines.md). Their instructions are in `src/bom_validator/prompts/`.

## With and without Claude

| | With Claude | Without Claude (`--offline`) |
| --- | --- | --- |
| Seven checks | Fixed rules, after Claude reviews the line classification | Fixed rules |
| RFQ comparison | A status and evidence for each requirement | A worksheet with the requirements and possible BOM lines |
| Supply chain | Tables and bulletins | Tables only |
| Page and slides | Written for this solution | Standard wording |

## Your data

- With Claude on, the contents of your files are sent to the Claude API under your own account. Check your organization's policy and your customer agreements first.
- The default model, Claude Opus 5.6, needs 30-day data retention. If your account has zero data retention, set another model in the settings.
- If a file carries a marking such as "Confidential", the run does not use Claude unless you allow it in the form or with `--allow-marked`. This is a simple text search and can miss a marking.
- Text in price columns is not read as part of a line item and does not appear in any output.
- Git ignores `output/` and your files in `sources/`. Never commit customer files.

## Settings

Copy `src/bom_validator/data/settings.toml`, change it, and pass it before the command: `bom-validator --config my-settings.toml serve`.

| Setting | Use |
| --- | --- |
| `requirements_term` | The word shown for the requirements document, such as RFQ, RFP or tender |
| `quantity_basis` | Whether component quantities are order totals or per system. Check this for each quoting tool. |
| `sources_dir` | Folder with accepted supply-chain sources. See [sources/README.md](sources/README.md). |
| `pptx_template` | Your organization's PowerPoint template |
| `[claude]` | Model and effort |

Vendor names for services, licenses and support levels are in `src/bom_validator/data/vendors.toml`. Vendors rename products often, so review the file regularly. Add a block to support another vendor.

## Limits

- Results depend on how clearly the BOM describes each item. The report lists its assumptions and the lines it did not recognize. An architect should review every result before quoting.
- The checks compare quantities and speeds. They do not confirm that a specific part is compatible with another.
- Exports that list one product with its options below it are read with the product quantity applied. Check the device counts in the report first, because every other check depends on them.
- Rack positions in the page and slides are illustrative.
- Old `.xls` files, PDFs that are only scanned images, and password-protected files cannot be read.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check src tests
```

The tests use a stand-in for Claude and cost nothing.

## License

[Apache License 2.0](LICENSE)
