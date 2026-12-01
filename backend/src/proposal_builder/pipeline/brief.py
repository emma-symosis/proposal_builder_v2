"""Step 5, before writing: the shared proposal brief.

Sections are written separately and in parallel, so no writer sees another's text. One small
Claude call gives them all the same starting point: the proposal's storyline, how the sections
follow on from each other, the names and terms to use identically, and which section explains
each shared topic in full (so the others refer to it instead of explaining it again).

Code checks the answer: a topic pointing at a section that isn't written is dropped, and the
lists are capped. The brief helps; it is not required. If the call fails, writing goes ahead
without it and the run's report says so.
"""

from __future__ import annotations

from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.proposal import Plan, ProposalBrief
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import trace_event
from proposal_builder.pipeline.base import PipelineContext

STEP = "proposal_brief"
MAX_ITEMS = 15


def render_input(smap: SolicitationMap, plan: Plan) -> str:
    reqs = {r.id: r for r in smap.requirements}
    lines = [
        "<rfp>",
        f"Client: {smap.client_name}"
        + (f" (also called {', '.join(smap.client_short_names)})" if smap.client_short_names else ""),
        f"Solicitation: {smap.solicitation_number} {smap.solicitation_title}".strip(),
        "Scored on:",
        *([f"- {e.name}" + (f" ({e.weight_text})" if e.weight_text else "") for e in smap.evaluation] or ["- (not stated)"]),
        "</rfp>",
        "<team>",
        *([f"- {a.role}" for a in plan.staff] or ["- (not chosen)"]),
        "</team>",
        "<outline>",
    ]
    for x in plan.sections:
        if x.mode != "write":
            continue
        asks = [reqs[i].summary for i in x.requirement_ids[:3] if i in reqs]
        lines.append(
            f"{'  ' * (x.level - 1)}{x.number} {x.heading} | {x.section_kind}"
            + (f" | {x.purpose}" if x.purpose else "")
            + (f" | answers: {'; '.join(asks)}" if asks else "")
        )
    lines.append("</outline>")
    return "\n".join(lines)


def check_brief(brief: ProposalBrief, plan: Plan) -> tuple[ProposalBrief, list[str]]:
    """Keeps only topics whose home section is written in this proposal, and caps the lists."""
    numbers = {x.number for x in plan.sections if x.mode == "write"}
    notes: list[str] = []
    homes, seen = [], set()
    for t in brief.topic_homes:
        key = " ".join(t.topic.lower().split())
        n = t.section.strip().removeprefix("Section ").removeprefix("section ").strip()
        if not key or key in seen:
            continue
        if n not in numbers:
            notes.append(f"Topic '{t.topic}' pointed to section '{t.section}', which isn't written in this proposal → dropped.")
            continue
        seen.add(key)
        homes.append(t.model_copy(update={"section": n}))
    glossary = [g for g in brief.glossary if g.term.strip() and g.meaning.strip()]
    if len(homes) > MAX_ITEMS or len(glossary) > MAX_ITEMS:
        notes.append(f"Brief lists cut to {MAX_ITEMS} items each.")
    return brief.model_copy(update={"topic_homes": homes[:MAX_ITEMS], "glossary": glossary[:MAX_ITEMS]}), notes


def make_brief(ctx: PipelineContext, smap: SolicitationMap, plan: Plan) -> tuple[ProposalBrief | None, list[str]]:
    prompt = load_prompt(ctx.settings.prompts_dir, STEP)
    try:
        brief = ctx.llm.call(
            STEP,
            ProposalBrief,
            system=prompt.text,
            user=render_input(smap, plan),
            meta={"item": "brief", "prompt": prompt.provenance()},
        )
    except Exception as exc:  # noqa: BLE001 — the brief helps the writers but is not required
        note = f"No shared brief: the call failed ({type(exc).__name__}: {exc}). Sections were written without it."
        trace_event("draft", "brief-failed", level="warn", error=str(exc)[:300])
        return None, [note]
    brief, notes = check_brief(brief, plan)
    if notes:
        trace_event("draft", "brief-repaired", level="warn", items=notes)
    return brief, notes
