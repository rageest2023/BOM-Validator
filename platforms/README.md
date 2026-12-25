# Use the BOM validator in an AI platform

You can use the validator without installing the code, by giving your AI platform the guidelines. How close you get depends on whether the platform can run Python and make files.

To download a file from the table, open its link and choose the download button on the GitHub page.

| Your platform | File to use | Who does the seven checks |
| --- | --- | --- |
| Accepts skills and runs Python, such as Glean | [bom-validator-skill.zip](bom-validator-skill.zip) | The validator program. The platform's model answers the questions that need judgment, and the program verifies the answers. |
| Accepts only text instructions, such as Serval | [bom-validator-instructions.md](bom-validator-instructions.md) | The platform's model. Results can vary between runs, so verify the counts. |

## What you get

This table comes from each vendor's public documentation, read in December 2026. The kit has not been run inside a Glean or Serval account yet. Test it there with a BOM you know before you rely on it.

| Result | The code | Glean, with the skill | Serval, with the text |
| --- | --- | --- | --- |
| BOM validation | Yes, fixed rules | Yes, the same fixed rules | Yes, done by the model |
| RFQ comparison | Yes, with a language model | Yes | Yes |
| Supply chain review | Yes, from your accepted sources | Yes, from the source files you provide | Yes, from sources in its knowledge base |
| Interactive HTML page | Yes | Yes | Not documented. You get the HTML as text to save. |
| PowerPoint | Yes | Yes | Not documented. You get a slide outline, or run the code for a finished file. |
| PDF of the slides | Yes, with LibreOffice | Export it from the PowerPoint file | Export it from your presentation tool |

## Glean

You need permission to create skills, and a chat model that can run code. Your administrator controls both.

1. Download [bom-validator-skill.zip](bom-validator-skill.zip).
2. In Glean, go to **Settings**, then **Skills**. Click **Add**, choose **Upload a Skill** and select the file.
3. In a chat, upload the BOM and the RFQ and ask: "Validate this BOM with the bom-validator skill. The deployment region is Germany. Make the customer page and presentation."

To give a team one fixed place for this, create an **Auto mode** agent, attach the skill to it, and use an input form trigger. Workflow mode agents cannot make slides or interactive pages.

Upload each BOM directly. Glean says that large spreadsheets linked from SharePoint or OneDrive may be cut short.

The Glean sandbox comes with the Python packages that the program needs for Excel, Word and PowerPoint files. Its documentation does not list packages for PDF files. If it cannot read a PDF quote, the skill tells the model to copy the table to a CSV file first. An Excel export avoids that step.

Glean's pages: [skills](https://docs.glean.com/user-guide/assistant/skills), [code sandbox](https://docs.glean.com/security/agent-sandbox-ptc), [slides](https://docs.glean.com/user-guide/assistant/slide-generation), [interactive pages](https://docs.glean.com/user-guide/assistant/html-artifacts), [Auto mode agents](https://docs.glean.com/agents/auto-mode-agent).

## Serval

This means Serval, the IT service management platform. It is built for help desk requests, so it covers the text results and not the finished customer files.

1. Go to **Skills** and click **New Skill**. Name it "BOM validator". As the description, enter "Validates data center BOMs and compares them with an RFQ".
2. Paste the text of [bom-validator-instructions.md](bom-validator-instructions.md) and click **Publish**. It fits within Serval's limit of 40,000 characters.
3. Limit the skill to the right people with an access profile. By default, everyone can use it.
4. Put your accepted supply-chain sources in the Serval knowledge base.
5. In a request, paste the BOM lines as text and give the deployment region.

Serval's documentation does not say that its agent can read an Excel or PDF attachment, so the steps above use pasted text. Its workflows can accept files and return files such as CSV and text. A workflow that returns the report or the HTML page as a file may be possible. Its documentation does not describe making PowerPoint files.

Serval's pages: [skills](https://docs.serval.com/sections/documentation/skills/overview.md), [workflows](https://docs.serval.com/sections/documentation/workflows/overview), [files in workflows](https://docs.serval.com/sections/release-notes/Jan-21-2026.md).

## Another platform

- If it accepts a skill folder with a `SKILL.md` file and can run Python 3.11 or later with `openpyxl`, `python-docx` and `python-pptx`, use the skill.
- Otherwise, paste the text file into the agent's instructions. If it is too long, put it in the agent's knowledge files, and use this as the instructions: "Follow bom-validator-instructions.md exactly for every BOM."

## Before you upload customer files

Your files go to the platform and to the model behind it. Check your organization's policy and your customer agreements first.
