"""Settings and vendor terminology."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path


def _data(name: str) -> dict:
    return tomllib.loads(resources.files("bom_validator").joinpath("data", name).read_text("utf-8"))


@dataclass(frozen=True)
class Settings:
    requirements_term: str = "RFQ"
    quantity_basis: str = "total"
    sources_dir: Path = Path("sources")
    pptx_template: str = ""
    provider: str = "claude"
    model: str = ""
    base_url: str = ""
    effort: str = ""
    max_tokens: int = 64000

    @classmethod
    def load(cls, path: str | Path | None = None) -> Settings:
        raw = _data("settings.toml")
        base = Path.cwd()
        if path:
            override = tomllib.loads(Path(path).read_text("utf-8"))
            raw = {**raw, **override, "llm": {**raw["llm"], **override.get("llm", {})}}
            base = Path(path).resolve().parent
        if "api_key" in raw["llm"]:
            raise ValueError("do not put a key in the settings file. Use the form or an environment variable")
        if raw["quantity_basis"] not in ("total", "per_system"):
            raise ValueError('quantity_basis must be "total" or "per_system"')
        template = raw["pptx_template"]
        return cls(
            requirements_term=raw["requirements_term"],
            quantity_basis=raw["quantity_basis"],
            sources_dir=base / raw["sources_dir"],
            pptx_template=str(base / template) if template else "",
            **raw["llm"],
        )


@dataclass(frozen=True)
class Vendor:
    key: str
    name: str
    bmc: str
    bmc_included: bool
    bmc_need: str
    patterns: dict[str, re.Pattern | None] = field(repr=False)

    def matches(self, kind: str, text: str) -> bool:
        pattern = self.patterns.get(kind)
        return bool(pattern and pattern.search(text))


@lru_cache
def vendors() -> dict[str, Vendor]:
    out = {}
    for key, raw in _data("vendors.toml").items():
        patterns = {
            k: re.compile("|".join(f"(?:{p})" for p in v), re.I) if v else None
            for k, v in raw.items()
            if isinstance(v, list)
        }
        out[key] = Vendor(key, raw["name"], raw["bmc"], raw["bmc_included"], raw["bmc_need"], patterns)
    return out


def prompt(name: str, **values: str) -> str:
    """Load an agent's instructions from prompts/<name>.md."""
    text = resources.files("bom_validator").joinpath("prompts", f"{name}.md").read_text("utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text
