# BOM-Validator

Helping Solution Architects ensure BOMs have the necessary components to be implemented.

A multi-agent system that helps pre-sales solution architects check a data center bill of materials (BOM) before it goes to a customer. It works with BOMs from Dell, Cisco, HPE, Lenovo, Supermicro and other vendors.

Upload one to ten BOMs (Excel, CSV or PDF quotes) and get:

- a validation report covering cabling, power, deployment services, self-encrypting drives, rack accessories, licensing and support
- an internal supply-chain advisory, based on sources that your organization accepts
- a comparison with the customer's RFQ
- an interactive HTML page that shows the racks, devices and parts
- a PowerPoint presentation, and a PDF of it, to share with the customer

Use the language model of your choice: Claude, OpenAI, Azure OpenAI, Google Gemini, or a model on your own server. You can also use it without the code, in an AI platform such as Glean or Serval: see [platforms/README.md](platforms/README.md).

This is an independent project. It is not affiliated with or endorsed by any vendor it names.

## Get started

You need Python 3.11 or later. Install [LibreOffice](https://www.libreoffice.org/) too if you want the PDF.

Then download the code. If you do not use Git, choose **Code**, then **Download ZIP** on the [repository page](https://github.com/rageest2023/BOM-Validator), unpack it, and start from the second line in that folder.

```bash
git clone https://github.com/rageest2023/BOM-Validator.git && cd BOM-Validator
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
bom-validator serve
```

Open <http://127.0.0.1:8080> and fill in the form. The form is available only on your own computer. Choose your language model provider there and enter your key.

To try it without a language model, use the fictional files in `examples/`:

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
| Orchestrator | Reads the files, runs the seven checks, starts the sub-agents in parallel and assembles the report. The model may correct how a line was classified, and every correction is listed. | The checks are fixed rules. The model cannot change a quantity or set a status. |
| BOM Visualizer | Builds the interactive page. The model writes the title, summary, highlights and device roles. | Models, quantities and specifications are copied from the BOM. |
| BOM QA | Compares the page with the BOM. The model reviews the wording. | Every line, quantity and number. A critical or major finding always means rework. |
| HTML to PPTX Converter | Builds the slides from the approved page. The model writes slide titles and takeaways. | Text with an unknown number or internal wording is replaced. |
| RFQ BOM Validator | Finds each requirement, gives it a status and cites BOM lines. | Each requirement must be quoted from the file, and each cited line must exist. |
| Supply Chain Risk Advisor | Reports what your accepted sources say about the parts. The model reads prose bulletins. | The bulletin must contain the quote and the part number. |

The visualization and presentation agents never receive the validation results, the supply-chain advisory or the RFQ.

The agents follow [docs/guidelines.md](docs/guidelines.md). Their instructions are in `src/bom_validator/prompts/`.

## Choose a language model

Pick the provider in the form, on the command line or in the settings file. Everyone uses their own account and key.

| Provider | `--provider` | Model | Key variable |
| --- | --- | --- | --- |
| Claude | `claude` (default) | Claude Opus 5.6 unless you name another | `ANTHROPIC_API_KEY`, or sign in with `ant auth login` ([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)) |
| OpenAI | `openai` | A model name | `OPENAI_API_KEY` |
| Azure OpenAI | `azure` | The name of your deployment | `AZURE_OPENAI_API_KEY` |
| Google Gemini | `gemini` | A model name | `GEMINI_API_KEY` |
| Your own server, such as Ollama or vLLM | `compatible` | The model name on that server | `LLM_API_KEY`, if the server needs one |

```bash
bom-validator --provider azure --base-url https://my-resource.openai.azure.com --model my-deployment serve
bom-validator --provider compatible --base-url http://localhost:11434/v1 --model my-model run BOM.xlsx --region Germany
```

A key typed in the form is used for that run only and is not saved. Do not put a key in a settings file.

The seven checks give the same result with every provider, unless the model corrects how a line was classified. The writing and the RFQ comparison depend on the model. Small models make more mistakes, so read the results closely.

A BOM with hundreds of lines needs a long context. Ollama uses a short context by default, so raise `num_ctx` for the model. The validator stops with an error if the server reports that it read only part of the input.

## With and without a language model

| | With a model | Without a model (`--offline`) |
| --- | --- | --- |
| Seven checks | Fixed rules, after the model reviews the line classification | Fixed rules |
| RFQ comparison | A status and evidence for each requirement | A worksheet with the requirements and possible BOM lines |
| Supply chain | Tables and bulletins | Tables only |
| Page and slides | Written for this solution | Standard wording |

## Your data

- With a language model on, the contents of your files are sent to the provider you chose, under your own account. A model on your own server keeps them there. Check your organization's policy and your customer agreements first.
- The default model, Claude Opus 5.6, needs 30-day data retention. If your account has zero data retention, set another model in the settings.
- If a file carries a marking such as "Confidential", the run does not use a language model unless you allow it in the form or with `--allow-marked`. This is a simple text search and can miss a marking.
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
| `[llm]` | Provider, model, endpoint and effort |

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
ruff check src tests tools platforms
```

The tests use stand-ins for the language models and cost nothing.

After you change the program or `docs/guidelines.md`, run `python tools/build_platforms.py` to update the files in `platforms/`.

## License

[Apache License 2.0](LICENSE)
