"""Builds the two files that people without the code upload to an AI platform.

platforms/bom-validator-skill.zip       a skill: instructions and the validator program
platforms/bom-validator-instructions.md the instructions and guidelines in one text file

Run it after every change to the guidelines or the program. A test fails when the files are out of date.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLATFORMS, PACKAGE = ROOT / "platforms", ROOT / "src" / "bom_validator"
WEB_ONLY = {"web.py", "form.html", "status.html", "base.html"}


def instructions() -> bytes:
    text = (PLATFORMS / "preface.md").read_text("utf-8") + (ROOT / "docs" / "guidelines.md").read_text("utf-8")
    return text.encode()


def skill() -> bytes:
    files = {p.relative_to(PLATFORMS / "skill").as_posix(): p.read_bytes()
             for p in (PLATFORMS / "skill").rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    files |= {f"scripts/bom_validator/{p.relative_to(PACKAGE).as_posix()}": p.read_bytes()
              for p in PACKAGE.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.name not in WEB_ONLY}
    files["references/instructions.md"] = instructions()
    files["references/supply-chain-sources.md"] = (ROOT / "sources" / "README.md").read_bytes()
    files["LICENSE"] = (ROOT / "LICENSE").read_bytes()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in sorted(files):  # a fixed order and date give the same bytes every time
            entry = zipfile.ZipInfo(f"bom-validator/{name}", (2026, 1, 1, 0, 0, 0))
            entry.create_system = 3  # the same on every operating system
            entry.external_attr = 0o644 << 16
            z.writestr(entry, files[name])
    return out.getvalue()


if __name__ == "__main__":
    (PLATFORMS / "bom-validator-instructions.md").write_bytes(instructions())
    (PLATFORMS / "bom-validator-skill.zip").write_bytes(skill())
