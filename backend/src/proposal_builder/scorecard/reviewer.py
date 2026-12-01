"""The scorecard's AI reviewer: grades each must-have requirement Met / Partly / Not met /
Can't tell, and must quote the proposal as proof.

It is deliberately separate from the writer (different prompt, no knowledge of which
pipeline produced the document) — the bad sample's checklist said "Meets" on every row
because the writer graded itself. Code then checks the reviewer: every requirement must
get exactly one grade, and a "met" or "partly met" whose quoted proof isn't in the
proposal is downgraded to "cannot tell".
"""

from __future__ import annotations

import re
from pathlib import Path

from proposal_builder.llm.client import StructuredLLM
from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.solicitation import Requirement, SolicitationMap
from proposal_builder.pipeline.readers.common import normalize_for_match
from proposal_builder.scorecard.document import ProposalDoc
from proposal_builder.scorecard.models import Check, CheckedGrade, ReviewBatch

STEP = "scorecard_review"
BATCH_SIZE = 40


def requirements_to_grade(smap: SolicitationMap) -> list[Requirement]:
    """Must-have requirements the proposal text itself has to answer."""
    return [r for r in smap.requirements if r.mandatory and r.kind == "narrative"]


def render_proposal(doc: ProposalDoc) -> str:
    lines = []
    for b in doc.blocks:
        if b.kind == "heading":
            lines.append(f"\n## {b.text}")
        elif b.kind == "table_row":
            lines.append(f"| {b.text}")
        else:
            lines.append(b.text)
    return "\n".join(lines).strip()


def _flat(text: str) -> str:
    return " ".join(normalize_for_match(text).replace("|", " ").split())


def evidence_found(evidence: str, proposal_flat: str) -> bool:
    """True when the quoted proof is in the proposal. Quotes shortened with "…" are
    checked piece by piece; very short pieces are ignored."""
    parts = [p for p in re.split(r"\.\.\.|…", evidence) if len(p.split()) >= 3]
    return bool(parts) and all(_flat(p) in proposal_flat for p in parts)


def review(
    llm: StructuredLLM,
    smap: SolicitationMap,
    doc: ProposalDoc,
    prompts_dir: Path,
    *,
    step: str = STEP,
    only_ids: set[str] | None = None,
) -> list[CheckedGrade]:
    """Grades the must-have requirements (or just `only_ids`). `step` picks the model settings
    in config/pipeline.yaml: "scorecard_review" for the scorecard, "review" inside the pipeline."""
    prompt = load_prompt(prompts_dir, STEP)
    reqs = [r for r in requirements_to_grade(smap) if only_ids is None or r.id in only_ids]
    proposal = render_proposal(doc)
    flat = _flat(proposal)
    by_id = {r.id: r for r in reqs}
    grades: dict[str, CheckedGrade] = {}

    for start in range(0, len(reqs), BATCH_SIZE):
        batch = reqs[start : start + BATCH_SIZE]
        listing = "\n".join(f'- {r.id} ({r.rfp_ref or "no ref"}): "{r.quote}" — {r.summary}' for r in batch)
        answer = llm.call(
            step,
            ReviewBatch,
            system=prompt.text,
            # The proposal is identical in every batch: cache it.
            user=[
                {"type": "text", "text": f"<proposal>\n{proposal}\n</proposal>", "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": f"<requirements>\n{listing}\n</requirements>"},
            ],
            meta={"item": f"requirements {start + 1}-{start + len(batch)}", "prompt": prompt.provenance()},
        )
        for g in answer.grades:
            r = by_id.get(g.requirement_id)
            if r is None or g.requirement_id in grades:
                continue  # unknown id or a second grade for the same requirement — ignore
            found = bool(g.evidence) and evidence_found(g.evidence, flat)
            final = g.grade
            if g.grade in ("met", "partly_met") and not found:
                final = "cannot_tell"
            grades[g.requirement_id] = CheckedGrade(
                requirement_id=r.id,
                requirement=r.summary,
                grade=final,
                reviewer_grade=g.grade,
                where=g.where,
                evidence=g.evidence,
                evidence_found=found,
                reason=g.reason,
            )

    for r in reqs:
        if r.id not in grades:
            grades[r.id] = CheckedGrade(
                requirement_id=r.id,
                requirement=r.summary,
                grade="not_graded",
                reviewer_grade="",
                where="",
                evidence="",
                evidence_found=False,
                reason="The reviewer skipped this one.",
            )
    return [grades[r.id] for r in reqs]


def answers_checks(grades: list[CheckedGrade]) -> list[Check]:
    total = len(grades)
    if not total:
        return [
            Check(
                id="answers.met",
                group="answers",
                label="Must-have requirements answered",
                status="n/a",
                details=["No must-have written requirements in the map."],
            )
        ]
    n = {k: sum(g.grade == k for g in grades) for k in ("met", "partly_met", "not_met", "cannot_tell", "not_graded")}
    share = n["met"] / total
    downgraded = sum(g.reviewer_grade in ("met", "partly_met") and not g.evidence_found for g in grades)
    return [
        Check(
            id="answers.met",
            group="answers",
            label="Must-have requirements fully answered (AI reviewer)",
            value=f"{n['met']}/{total}",
            target="≥ 90%",
            status="pass" if share >= 0.9 else "warn" if share >= 0.7 else "fail",
            details=[
                f"partly: {n['partly_met']} · not met: {n['not_met']} · can't tell: {n['cannot_tell']}"
                f" · not graded: {n['not_graded']}"
            ],
        ),
        Check(
            id="answers.not_met",
            group="answers",
            label="Must-have requirements not answered at all",
            value=n["not_met"],
            target="0",
            status="pass" if not n["not_met"] else "fail",
            details=[f"{g.requirement_id}: {g.requirement}" for g in grades if g.grade == "not_met"][:20],
        ),
        Check(
            id="answers.unproven_grades",
            group="answers",
            label="Reviewer grades downgraded (quoted proof not in the proposal)",
            value=downgraded,
            status="info",
        ),
    ]
