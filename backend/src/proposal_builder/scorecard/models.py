"""Shapes used by the scorecard: its rules (config/scorecard.yaml), each check's result,
the AI reviewer's grades, and the finished scorecard."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

Status = Literal["pass", "warn", "fail", "info", "n/a"]

GROUPS: dict[str, str] = {
    "structure": "Follows the RFP",
    "answers": "Answers every requirement",
    "client": "Written for this client",
    "facts": "Facts are right",
    "hygiene": "Clean",
    "length": "Right size",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ── rules ───────────────────────────────────────────────────────────────────────────────


class Thresholds(_Strict):
    client_mentions_per_1k_min: float
    sections_naming_client_min: float = Field(ge=0, le=1)
    scope_numbers_echoed_min: float = Field(ge=0, le=1)
    hedging_per_1k_max: float
    hype_per_1k_max: float
    duplicate_paragraph_min_words: int = Field(gt=0)


class WordLists(_Strict):
    hype: list[str]
    hedging: list[str]


class ScorecardRules(_Strict):
    thresholds: Thresholds
    word_lists: WordLists
    leftover_markers: list[str]


def load_rules(config_dir: Path) -> ScorecardRules:
    path = config_dir / "scorecard.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    return ScorecardRules.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


# ── results ─────────────────────────────────────────────────────────────────────────────


class Check(_Strict):
    id: str = Field(description="Stable id used to line up scorecards, e.g. 'hygiene.leftover_markers'.")
    group: str
    label: str
    value: Any = None
    target: str = ""
    status: Status
    details: list[str] = []


class ReviewGrade(_Strict):
    """The AI reviewer's verdict on one requirement — and the scorecard's own check of it."""

    requirement_id: str
    grade: Literal["met", "partly_met", "not_met", "cannot_tell"]
    where: str = Field(description="Heading of the section where the answer is, or empty string.")
    evidence: str = Field(description="Exact words copied from the proposal that answer it, or empty string.")
    reason: str = Field(description="One short sentence explaining the grade.")


class ReviewBatch(_Strict):
    grades: list[ReviewGrade]


class CheckedGrade(_Strict):
    requirement_id: str
    requirement: str
    grade: Literal["met", "partly_met", "not_met", "cannot_tell", "not_graded"]
    reviewer_grade: str
    where: str
    evidence: str
    evidence_found: bool
    reason: str


class Scorecard(_Strict):
    label: str
    document: str
    created_at: str
    inputs: dict[str, Any]
    checks: list[Check]
    grades: list[CheckedGrade] = []
    section_words: list[dict[str, Any]] = []
    review_cost_usd: float | None = None

    def by_id(self) -> dict[str, Check]:
        return {c.id: c for c in self.checks}

    def counts(self) -> dict[str, int]:
        out = {"pass": 0, "warn": 0, "fail": 0}
        for c in self.checks:
            if c.status in out:
                out[c.status] += 1
        return out
