"""Scores a run's solicitation map against an answer key (evals/*.yaml).

Turns "the map looks good" into numbers: how many of the requirements, outline sections,
rules and entry requirements a person knows the RFP contains were actually found. Run it
after every prompt, model or code change on the same RFP to see whether things improved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from proposal_builder.pipeline.readers.common import normalize_for_match


class KeyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    match: list[list[str]]
    field: str | None = None


class AnswerKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    input_folder: str | None = None
    outline: list[KeyItem] = []
    rules: list[KeyItem] = []
    entry_requirements: list[KeyItem] = []
    requirements: list[KeyItem] = []
    # Used by the proposal scorecard (`pipeline scorecard --case`), not by `pipeline score`.
    client_names: list[str] = []
    scope_numbers: list[KeyItem] = []


class ItemResult(BaseModel):
    id: str
    found: bool
    matched_by: str | None = None


class Score(BaseModel):
    key: str
    sections: dict[str, list[ItemResult]]

    def totals(self) -> dict[str, tuple[int, int]]:
        return {k: (sum(r.found for r in v), len(v)) for k, v in self.sections.items()}


def load_key(path: Path) -> AnswerKey:
    return AnswerKey.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _find(item: KeyItem, candidates: list[tuple[str, str]]) -> ItemResult:
    for label, text in candidates:
        for group in item.match:
            if all(normalize_for_match(term) in text for term in group):
                return ItemResult(id=item.id, found=True, matched_by=label)
    return ItemResult(id=item.id, found=False)


def score_map(smap: dict[str, Any], key: AnswerKey) -> Score:
    reqs = [(r["id"], normalize_for_match(f"{r['quote']} {r['summary']}")) for r in smap.get("requirements", [])]
    # Q&A-driven changes may be recorded as later_changes rather than requirements — both count.
    changes = [
        (f"change: {c['topic']}", normalize_for_match(f"{c['topic']} {c['summary']}")) for c in smap.get("later_changes", [])
    ]
    entries = [
        (f"entry {i}", normalize_for_match(f"{e['quote']} {e['summary']}"))
        for i, e in enumerate(smap.get("entry_requirements", []), 1)
    ]
    outline = [(s["heading"], normalize_for_match(s["heading"])) for s in smap.get("outline", [])]
    rules = smap.get("rules", {})
    return Score(
        key=key.name,
        sections={
            "outline": [_find(i, outline) for i in key.outline],
            "rules": [_find(i, [(i.field or "", normalize_for_match(str(rules.get(i.field or "") or "")))]) for i in key.rules],
            "entry_requirements": [_find(i, entries) for i in key.entry_requirements],
            "requirements": [_find(i, reqs + changes) for i in key.requirements],
        },
    )


def latest_map(run_dir: Path) -> dict[str, Any]:
    # Stage files are named <timestamp>_<stage slug>.json; the slug turns "_" into "-".
    snaps = sorted((run_dir / "stages").glob("*_solicitation-map.json"))
    if not snaps:
        raise FileNotFoundError(f"No solicitation map in {run_dir} — run Step 2 first.")
    return json.loads(snaps[-1].read_text(encoding="utf-8"))["data"]["map"]


def score_markdown(score: Score) -> str:
    lines = [f"# Score against answer key: {score.key}\n"]
    for section, (found, total) in score.totals().items():
        lines.append(f"- **{section}**: {found}/{total}")
    for section, items in score.sections.items():
        missed = [r.id for r in items if not r.found]
        lines.append(f"\n## {section}\n")
        lines.append("Missed: " + (", ".join(missed) if missed else "none"))
        lines.append("")
        lines.extend(f"- {'✓' if r.found else '✗'} {r.id}" + (f" — {r.matched_by}" if r.matched_by else "") for r in items)
    return "\n".join(lines) + "\n"
