"""Step 6 — code fills in the facts. No AI.

Every `{{placeholder}}` the writer used is replaced from config/facts.yaml or the library
card it names; block placeholders become whole tables (team, references, profiles,
company details, insurance), built from the cards. Hours are added up by code, so the
team table, the schedule and the total always agree.

Anything that can't be filled — a fact with no value, a fee nobody recorded, a reference
that hasn't agreed, a placeholder that doesn't exist — becomes `[NEEDS: …]` in the text and
an item on the team's to-do list with an owner. Nothing is guessed.
"""

from __future__ import annotations

from proposal_builder.models.proposal import (
    Block,
    DraftResult,
    FilledProposal,
    FilledSection,
    OpenItem,
    OwnerRole,
    Plan,
)
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.figures import build_figures
from proposal_builder.pipeline.placeholders import PLACEHOLDER, Resolver


def owner_for(key: str) -> OwnerRole:
    if key.endswith(".fee"):
        return "finance"
    if ".reference" in key:
        return "references"
    if key.endswith(".hours"):
        return "staffing"
    return "content"


def fill_blocks(blocks: list[Block], resolver: Resolver) -> list[Block]:
    out: list[Block] = []
    for b in blocks:
        whole = PLACEHOLDER.fullmatch(b.text.strip()) if b.kind in ("placeholder_block", "paragraph") else None
        if whole:
            expanded = resolver.block(whole.group(1))
            if expanded is not None:
                out += expanded
                continue
        out.append(
            Block(
                kind="paragraph" if b.kind == "placeholder_block" else b.kind,
                text=resolver.fill_text(b.text),
                items=[resolver.fill_text(i) for i in b.items],
                rows=[[resolver.fill_text(c) for c in r] for r in b.rows],
            )
        )
    return out


def fill_sections(
    ctx: PipelineContext, plan: Plan, drafts: DraftResult, keys: set[str] | None = None
) -> tuple[list[FilledSection], list[OpenItem], int]:
    """Fills the drafted sections (all, or only `keys`). Returns sections, open items and the number of placeholders filled."""
    resolver = Resolver(ctx.config.facts, ctx.library, plan)
    by_key = {d.key: d for d in drafts.sections}
    sections: list[FilledSection] = []
    items: list[OpenItem] = []
    seen: set[tuple[str, str]] = set()
    for s in plan.sections:
        if keys is not None and s.key not in keys:
            continue
        d = by_key.get(s.key)
        before = len(resolver.missing)
        unknown_before = len(resolver.unknown)
        blocks = fill_blocks(d.draft.blocks, resolver) if d else []
        if s.mode == "pointer":
            # Repeats another section (Step 4b): one line saying where it is answered.
            t = next((x for x in plan.sections if x.key == s.points_to), None)
            where_to = f"Section {t.number}, {t.heading}" if t else "the sections above"
            blocks = [Block(kind="paragraph", text=f"This item is answered in {where_to}.", items=[], rows=[])]
        where = f"{s.number} {s.heading}"
        for m in resolver.missing[before:]:
            if (m.key, where) not in seen:
                seen.add((m.key, where))
                items.append(OpenItem(needs=m.needs, where=where, source="missing_fact", owner_role=owner_for(m.key)))
        for k in resolver.unknown[unknown_before:]:
            items.append(
                OpenItem(
                    needs=f"The writer used a placeholder that doesn't exist: {{{{{k}}}}}",
                    where=where,
                    source="unknown_placeholder",
                    owner_role="content",
                )
            )
        if d:
            items += [
                OpenItem(needs=g.needs, where=where, requirement_id=g.requirement_id, source="writer") for g in d.draft.gaps
            ]
        sections.append(FilledSection(key=s.key, number=s.number, heading=s.heading, level=s.level, blocks=blocks))
    return sections, items, resolver.filled


class FillFactsStage:
    name = "fill_facts"
    title = "Fill placeholders from the fact sheet and library cards; add up hours"
    output_model = FilledProposal

    def run(self, ctx: PipelineContext) -> FilledProposal:
        plan: Plan = ctx.outputs["plan"]
        drafts: DraftResult = ctx.outputs["draft"]
        sections, items, filled = fill_sections(ctx, plan, drafts)
        figures, figure_notes = build_figures(ctx, plan, drafts)
        result = FilledProposal(
            sections=sections,
            open_items=items,
            placeholders_filled=filled,
            total_hours=sum(a.hours for a in plan.staff),
            figures=figures,
            figure_notes=figure_notes,
        )
        unknown = [i for i in items if i.source == "unknown_placeholder"]
        trace_stage(
            self.name,
            result,
            placeholders_filled=filled,
            open_items=len(items),
            missing_facts=sum(i.source == "missing_fact" for i in items),
            unknown_placeholders=len(unknown),
            figures=len(figures),
            figures_left_out=len(figure_notes),
        )
        for note in figure_notes:
            trace_event(self.name, "figure-left-out", level="warn", message=note)
        if unknown:
            trace_event(self.name, "unknown-placeholders", level="error", items=[i.needs for i in unknown])
        return result
