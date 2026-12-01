"""Step 7's second reviewer: reads the whole proposal for problems no single section shows.

Each section is written separately, so only a reader of the whole document sees that two
sections say the same thing, that hours or dates disagree between them, or that a published
clarification was ignored. One Claude call reads everything and lists the problems, each
with the section whose writer should fix it and a quote that shows it.

Code then checks the answer: an issue whose quote is not in the proposal is dropped (the
reviewer must point at real text), and an issue that names a section that wasn't written by
the AI (the checklist, the contents) goes to the team's to-do list instead of a writer.
"""

from __future__ import annotations

from dataclasses import dataclass

from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.proposal import Figure, Plan, ProposalIssue, ProposalReview
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.clarifications import clarifications
from proposal_builder.pipeline.figures import figure_text
from proposal_builder.scorecard.document import ProposalDoc
from proposal_builder.scorecard.reviewer import _flat, evidence_found, render_proposal

STEP = "proposal_review"


@dataclass
class CheckedIssue:
    issue: ProposalIssue
    key: str  # the planned section to rewrite, or "" when a person must fix it
    where: str

    def as_dict(self, outcome: str) -> dict[str, object]:
        return {**self.issue.model_dump(), "section_key": self.key, "outcome": outcome}


def with_figures(text: str, plan: Plan, figures: list[Figure]) -> str:
    """The proposal text with each figure's data, in words, right after its section's heading."""
    if not figures:
        return text
    lines = text.splitlines()
    for s in plan.sections:
        figs = [figure_text(f) for f in figures if f.key == s.key]
        heading = f"## {s.number} {s.heading}".strip()
        if figs and heading in lines:
            at = lines.index(heading) + 1
            lines[at:at] = figs
    return "\n".join(lines)


def render_input(
    smap: SolicitationMap, plan: Plan, doc: ProposalDoc, qa_lines: list[str], figures: list[Figure] | None = None
) -> str:
    team = ", ".join(f"{a.name} ({a.role}, {a.hours} h)" for a in plan.staff) or "none"
    return "\n".join(
        [
            "<rfp>",
            f"Client: {smap.client_name}",
            f"Solicitation: {smap.solicitation_number} {smap.solicitation_title}".strip(),
            f"Planned team: {team}",
            "</rfp>",
            "<clarifications>",
            *(qa_lines or ["(none)"]),
            "</clarifications>",
            "<proposal>",
            with_figures(render_proposal(doc), plan, figures or []),
            "</proposal>",
        ]
    )


def review_whole(
    ctx: PipelineContext, smap: SolicitationMap, plan: Plan, doc: ProposalDoc, figures: list[Figure] | None = None
) -> tuple[list[CheckedIssue], list[dict[str, object]]]:
    """Returns the issues that survived code's checks, and the dropped ones (for the trace)."""
    prompt = load_prompt(ctx.settings.prompts_dir, STEP)
    qa = clarifications(ctx.outputs.get("ingest"))
    answer = ctx.llm.call(
        STEP,
        ProposalReview,
        system=prompt.text,
        user=render_input(smap, plan, doc, [c.line(limit=300) for c in qa], figures),
        meta={"item": "whole proposal", "prompt": prompt.provenance()},
    )
    flat = _flat(render_proposal(doc))
    writable = {s.number: s for s in plan.sections if s.mode == "write"}
    kept: list[CheckedIssue] = []
    dropped: list[dict[str, object]] = []
    for i in answer.issues:
        if i.quote and not evidence_found(i.quote, flat):
            dropped.append({**i.model_dump(), "why_dropped": "quote not found in the proposal"})
            continue
        if not i.quote and i.kind != "clarification_missed":
            dropped.append({**i.model_dump(), "why_dropped": "no quote"})
            continue
        s = writable.get(i.fix_in.strip().rstrip("."))
        where = ", ".join(i.sections) if i.sections else (f"{s.number} {s.heading}" if s else "")
        kept.append(CheckedIssue(issue=i, key=s.key if s else "", where=where))
    return kept, dropped
