"""Builds, saves, prints and compares scorecards.

A scorecard is graded against the RFP it answers: the Step 2 solicitation map and Step 1
file list come from a v2 trace folder, and the client's name and scope numbers from the
RFP's test case (evals/<rfp>.yaml). The same RFP inputs are used for every proposal
being compared — human, v1 or v2 — so the numbers line up.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from proposal_builder.config.business import BusinessConfig
from proposal_builder.llm.client import StructuredLLM
from proposal_builder.models.rfp import IngestResult
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.scorecard.checks import ScopeNumber, ScoreInputs, run_code_checks
from proposal_builder.scorecard.document import load_proposal
from proposal_builder.scorecard.models import GROUPS, Scorecard, ScorecardRules
from proposal_builder.scorecard.reviewer import answers_checks, review


def load_rfp_outputs(trace_dir: Path) -> tuple[SolicitationMap | None, IngestResult | None]:
    """The newest Step 2 map and Step 1 result in a v2 trace folder."""
    stages = trace_dir / "stages"
    smap = ingest = None
    maps = sorted(stages.glob("*_solicitation-map.json"))
    if maps:
        smap = SolicitationMap.from_saved(json.loads(maps[-1].read_text(encoding="utf-8"))["data"]["map"])
    ingests = sorted(stages.glob("*_ingest.json"))
    if ingests:
        ingest = IngestResult.model_validate(json.loads(ingests[-1].read_text(encoding="utf-8"))["data"])
    return smap, ingest


def build_scorecard(
    proposal: Path,
    *,
    label: str,
    rules: ScorecardRules,
    config: BusinessConfig,
    smap: SolicitationMap | None = None,
    ingest: IngestResult | None = None,
    client_names: list[str] | None = None,
    scope_numbers: list[ScopeNumber] | None = None,
    llm: StructuredLLM | None = None,
    prompts_dir: Path | None = None,
    today: date | None = None,
    inputs_note: dict[str, Any] | None = None,
) -> Scorecard:
    doc = load_proposal(proposal)
    inp = ScoreInputs(
        doc=doc,
        rules=rules,
        budgets=config.budgets,
        facts=config.facts,
        smap=smap,
        ingest=ingest,
        client_names=client_names or [],
        scope_numbers=scope_numbers or [],
        today=today or date.today(),
    )
    checks = run_code_checks(inp)
    grades = []
    if llm is not None and smap is not None and prompts_dir is not None:
        grades = review(llm, smap, doc, prompts_dir)
        checks = [*checks, *answers_checks(grades)]
    order = list(GROUPS)
    checks.sort(key=lambda c: order.index(c.group) if c.group in order else len(order))
    return Scorecard(
        label=label,
        document=str(proposal),
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        inputs={
            "solicitation_map": smap is not None,
            "ingest": ingest is not None,
            "client_names": client_names or [],
            "scope_numbers": len(scope_numbers or []),
            "ai_review": bool(grades),
            **(inputs_note or {}),
        },
        checks=checks,
        grades=grades,
        section_words=[{"heading": s.heading, "prose_words": s.prose_words, "table_words": s.table_words} for s in doc.sections],
    )


def save(card: Scorecard, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "scorecard.json").write_text(card.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "SCORECARD.md").write_text(to_markdown(card), encoding="utf-8")
    return out_dir


def load(path: Path) -> Scorecard:
    if path.is_dir():
        path = path / "scorecard.json"
    return Scorecard.model_validate_json(path.read_text(encoding="utf-8"))


_ICON = {"pass": "✅", "warn": "⚠️", "fail": "❌", "info": "·", "n/a": "—"}


def _cell(v: object) -> str:
    return "—" if v is None else str(v).replace("|", "\\|")


def to_markdown(card: Scorecard) -> str:
    c = card.counts()
    out = [
        f"# Scorecard: {card.label}\n",
        f"*{Path(card.document).name} · {card.created_at}*\n",
        f"**{c['pass']} pass · {c['warn']} warn · {c['fail']} fail**\n",
    ]
    for group, title in GROUPS.items():
        rows = [x for x in card.checks if x.group == group]
        if not rows:
            continue
        out.append(f"\n## {title}\n\n| | Check | Value | Target |\n|---|---|---|---|")
        out += [f"| {_ICON[x.status]} | {x.label} | {_cell(x.value)} | {_cell(x.target)} |" for x in rows]
        for x in rows:
            if x.details and x.status in ("fail", "warn", "info"):
                out.append(f"\n<details><summary>{x.label}</summary>\n")
                out += [f"- {d}" for d in x.details]
                out.append("\n</details>")
    out.append("\n## Words per top-level section\n\n| Section | Paragraphs | Tables |\n|---|---:|---:|")
    out += [f"| {_cell(s['heading'])} | {s['prose_words']:,} | {s['table_words']:,} |" for s in card.section_words]
    if card.grades:
        out.append(
            "\n## Requirement grades (AI reviewer, checked by code)\n\n"
            "| Id | Requirement | Grade | Where | Why |\n|---|---|---|---|---|"
        )
        for g in card.grades:
            grade = g.grade + (
                "" if g.grade == g.reviewer_grade or not g.reviewer_grade else f" (reviewer said {g.reviewer_grade})"
            )
            out.append(f"| {g.requirement_id} | {_cell(g.requirement)} | {grade} | {_cell(g.where)} | {_cell(g.reason)} |")
    out.append(f"\n*Inputs: {json.dumps(card.inputs)}*")
    return "\n".join(out) + "\n"


def compare_markdown(cards: list[Scorecard]) -> str:
    """One row per check, one column per scorecard — the side-by-side view."""
    ids: list[str] = []
    for card in cards:
        ids += [x.id for x in card.checks if x.id not in ids]
    maps = [card.by_id() for card in cards]
    head = "| Check | " + " | ".join(card.label for card in cards) + " |"
    out = ["# Scorecard comparison\n", head, "|---|" + "---|" * len(cards)]
    for cid in ids:
        label = next(m[cid].label for m in maps if cid in m)
        cells = []
        for m in maps:
            x = m.get(cid)
            cells.append("—" if x is None or x.status == "n/a" else f"{_ICON[x.status]} {_cell(x.value)}")
        out.append(f"| {label} | " + " | ".join(cells) + " |")
    totals = [card.counts() for card in cards]
    out.append("| **pass · warn · fail** | " + " | ".join(f"**{t['pass']} · {t['warn']} · {t['fail']}**" for t in totals) + " |")
    return "\n".join(out) + "\n"
