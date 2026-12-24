# Accepted supply-chain sources

The Supply Chain Risk Advisor reports only what the files in this folder say. If the folder has no sources, the advisory comes back as "blocked".

Add only publications from your BOM vendor that your organization allows you to use. Git ignores everything here except this file and the example, so your internal documents are not committed.

## Table of parts (works with and without Claude)

Copy `accepted-sources.example.csv`, give the copy a name without `.example`, and replace the fictional rows.

| Column | Required | Content |
| --- | --- | --- |
| `part_number` | Yes | The part number as it appears in the BOM. Spaces and dashes are ignored. |
| `vendor` | Column only | `Dell`, `Cisco`, `HPE`, `Lenovo` or `Supermicro`. Leave it empty to match any vendor. |
| `status` | Yes | The status in the publication's own words. |
| `replacement` | No | The replacement part that the publication names. |
| `regions` | Yes | Countries or regions, separated by semicolons, or `Global`. They must match the region you type in the form. |
| `publication` | Yes | Title of the publication. |
| `published` | Yes | Publication date. |
| `link` | No | Link to the publication. |
| `note` | No | Anything the reader should know. |

## Bulletins (need Claude)

You can also add PDF, Word, text or Excel bulletins. Claude looks for the BOM's part numbers in them. A finding is kept only if the bulletin contains the quoted sentence and the part number.
