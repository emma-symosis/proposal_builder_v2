"""Loads AI instructions from `prompts/<name>.md`.

Each prompt file starts with a small header so every run records exactly which version of
the instructions produced its output:

    ---
    name: solicitation_map
    version: 1
    ---
    You are reading a complete RFP...

Bump `version` whenever the wording changes. The trace stores name + version + a content
hash, so two runs that differ only in prompt wording can be told apart and compared.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    text: str

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:12]

    def provenance(self) -> dict[str, object]:
        return {"name": self.name, "version": self.version, "sha": self.sha}


def load_prompt(prompts_dir: Path, name: str) -> Prompt:
    path = prompts_dir / f"{name}.md"
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---"):
        raise ValueError(f"{path} must start with a '---' header containing name and version")
    _, header, body = raw.split("---", 2)
    meta = yaml.safe_load(header) or {}
    if meta.get("name") != name or not isinstance(meta.get("version"), int):
        raise ValueError(f"{path}: header must set name: {name} and an integer version")
    return Prompt(name=name, version=meta["version"], text=body.strip())
