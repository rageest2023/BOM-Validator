"""Find restrictive classification markings such as "Confidential" in uploaded files."""

from __future__ import annotations

import re
from pathlib import Path

from .models import Document
from .readers import UnreadableFile, read_document

MARKING = re.compile(
    r"\b(strictly confidential|confidential|internal use only|internal use|restricted|top secret|secret|"
    r"proprietary|do not (distribute|forward|copy|share)|not for (external )?distribution|under nda)\b",
    re.I,
)
# Page footers often put this beside a company name and page number, so a longer line counts too.
FOOTER = re.compile(r"\b(confidential (and|&) proprietary|proprietary (and|&) confidential)\b", re.I)


def find_marking(document: Document) -> str | None:
    """Return the first marking. Only short lines and the file name count, because long
    paragraphs often mention confidentiality without marking the document."""
    if m := MARKING.search(re.sub(r"[_-]+", " ", document.filename)):
        return f'"{m[0]}" in the file name'
    for where, text in document.sections:
        for line in text.splitlines():
            if m := (MARKING.search(line) if len(line) <= 80 else FOOTER.search(line) if len(line) <= 160 else None):
                return f'"{m[0]}" at {where}'
    return None


def find_in_file(path: Path, filename: str) -> str | None:
    try:
        return find_marking(read_document(path, filename))
    except UnreadableFile:
        return None
