"""Step 4b — a second AI reads the outline as a whole, fixes its structure and picks the
team and past projects.

Step 4a designs the outline one decision at a time; this step judges the result. Two
Iowa State runs (Nov 2026) showed the same faults both times: Past Performance dropped,
a required attachment that repeated "Required Specifications" written out twice, twenty
short forms as top-level sections, and specification answers with no projects to cite.
The team came from a keyword rule, which picked two people for a training RFP.

One Claude call sees the RFP summary, the outline, the unused house sections and short
versions of every approved library card. It answers with:
- **edits** to the outline: bring back a house section, group short sections under one
  heading, mark a section as repeating another (it then only points to it), remove an
  added section;
- the **team** (each person's role and why), the **past projects** (why), and which
  projects each experience-type section should cite.

Code keeps the hard rules: an edit is applied only when it is valid (the RFP's required
sections are never removed or renamed; house sections come from the template); picks must
be approved, available library cards; Step 4a's repairs run again afterwards. Everything
applied or refused is recorded with its reason. When the answer is unusable the plan falls
back to the code's own picks. People still change picks and hours at the plan approval.
"""

from __future__ import annotations

from proposal_builder.config.business import TemplateSection
from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.library import Library
from proposal_builder.models.proposal import (
    DesignedSection,
    OutlineDesign,
    OutlineEdit,
    OutlineResult,
    PersonChoice,
    PlanReview,
    PlanReviewResult,
    ProjectChoice,
)
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.clarifications import Clarification, clarifications
from proposal_builder.pipeline.stages.outline import applicable, extras_allowed, fix_design, prescribed

MAX_TEAM = 6
CARD_CHARS = 320


def _short(text: str, limit: int = CARD_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


# ── the AI's input ──────────────────────────────────────────────────────────────────────


def render_input(
    smap: SolicitationMap,
    design: OutlineDesign,
    unused: list[TemplateSection],
    lib: Library,
    wanted: dict[str, int],
    references: int,
    suggestions: tuple[list[str], list[str]],
) -> str:
    rules = smap.rules
    reqs = {r.id: r for r in smap.requirements}
    lines = [
        "<rfp>",
        f"Client: {smap.client_name}",
        f"Solicitation: {smap.solicitation_number} {smap.solicitation_title}".strip(),
        f"Proposal type: {smap.proposal_type}",
        f"Page limit: {rules.page_limit_pages or 'none stated'}",
        f"References wanted: {references}",
        "Structure: "
        + (
            "prescribed by the RFP (only its sections; house content only inside them)"
            if prescribed(smap)
            else "not prescribed (Symosis's standard outline)"
        ),
        "Types of work found by keyword: " + (", ".join(f"{k} ({v} mentions)" for k, v in wanted.items()) or "none"),
        "</rfp>",
        "<scoring>",
        *([f"- {e.name}" + (f" ({e.weight_text})" if e.weight_text else "") for e in smap.evaluation] or ["(none stated)"]),
        "</scoring>",
        "<outline>",
    ]
    parents = {d.id: d.parent_id for d in design.sections}

    def depth(sid: str) -> int:
        n = 0
        while parents.get(sid):
            sid, n = parents[sid], n + 1
        return n

    for d in design.sections:
        src = d.origin + (f" {d.rfp_ref}" if d.rfp_ref else "") + (f" {d.template_id}" if d.template_id else "")
        answers = "; ".join(f"{i} {reqs[i].summary}" for i in d.requirement_ids if i in reqs)
        lines.append(
            f"{'  ' * depth(d.id)}- {d.id} | {d.heading} | {src} | kind {d.section_kind}"
            + (f" | requirements: {answers}" if answers else "")
        )
    lines += ["</outline>", "<unused_house_sections>"]
    lines += [f"- {t.id} | {t.heading} | kind {t.kind} | {t.purpose}" for t in unused] or ["(none)"]
    lines += ["</unused_house_sections>", "<people>"]
    for p in lib.people:
        if p.approved and p.available:
            facts = [p.title, f"work: {', '.join(p.work_types) or '—'}"]
            if p.certifications:
                facts.append(f"certs: {', '.join(p.certifications)}")
            if p.years_experience:
                facts.append(f"{p.years_experience} yrs")
            lines.append(f"- {p.id} | {p.name} | {' | '.join(facts)} | {_short(p.bio)}")
    lines += ["</people>", "<projects>"]
    for j in lib.projects:
        if j.approved:
            ref = "reference agreed" if j.reference and j.reference.consent_date else "reference not confirmed"
            lines.append(
                f"- {j.id} | {j.client} | {j.industry} | work: {', '.join(j.work_types) or '—'} | {j.period or '—'} | {ref}"
                f" | {_short(j.summary)}" + (f" Outcome: {_short(j.outcome, 160)}" if j.outcome else "")
            )
    team, projects = suggestions
    lines += [
        "</projects>",
        '<keyword_suggestions note="what a keyword rule would pick; a starting point, not an answer">',
        f"Team: {', '.join(team) or 'none'}",
        f"Projects: {', '.join(projects) or 'none'}",
        "</keyword_suggestions>",
    ]
    return "\n".join(lines)


# ── applying the answer ─────────────────────────────────────────────────────────────────


def _descendants(secs: list[DesignedSection], sid: str) -> list[DesignedSection]:
    out, frontier = [], {sid}
    for d in secs:  # parents are listed before their subsections
        if d.parent_id in frontier:
            out.append(d)
            frontier.add(d.id)
    return out


def apply_edits(
    design: OutlineDesign,
    edits: list[OutlineEdit],
    unused: list[TemplateSection],
    qa: list[Clarification],
) -> tuple[OutlineDesign, dict[str, str], list[str], list[str]]:
    """Applies the valid edits. Returns the new design, pointers (section → section that
    answers it), what was applied and what was refused."""
    secs = [d.model_copy(deep=True) for d in design.sections]
    pointers: dict[str, str] = {}
    applied: list[str] = []
    refused: list[str] = []
    templates = {t.id: t for t in unused}
    groups = 0

    def find(sid: str) -> DesignedSection | None:
        return next((d for d in secs if d.id == sid), None)

    for e in edits:
        why = f" — {e.reason}" if e.reason else ""
        if e.action == "add_house_section":
            t = templates.get(e.template_id)
            if t is None:
                refused.append(f"Add '{e.template_id}': not an unused, applicable house section.")
                continue
            if any(d.template_id == t.id for d in secs):
                refused.append(f"Add '{t.heading}': already in the outline.")
                continue
            after = find(e.target_id)
            # A template subsection (past performance under "About Symosis") goes under its template
            # parent when that is in the outline, at the end of it.
            home = next((d for d in secs if t.parent and d.template_id == t.parent), None)
            if home is not None and (after is None or (after is not home and after.parent_id != home.id)):
                after = home
            parent_id = home.id if home is not None else (after.parent_id if after else "")
            new = DesignedSection(
                id=f"H-{t.id}",
                parent_id=parent_id,
                heading=t.heading,
                origin="house",
                template_id=t.id,
                rfp_ref="",
                section_kind=t.kind,
                purpose=t.purpose,
                requirement_ids=[],
                qa_ids=[c.id for c in qa] if t.kind in ("understanding", "pricing") else [],
                criteria_ids=[],
                change_ids=[],
            )
            if after:
                tail = _descendants(secs, after.id)
                at = secs.index(tail[-1] if tail else after) + 1
            else:
                at = len(secs)
            secs.insert(at, new)
            del templates[t.id]
            applied.append(f"Added the house section '{t.heading}'{why}")
        elif e.action == "group":
            members = [find(i) for i in e.section_ids]
            if len(e.section_ids) < 2 or any(m is None for m in members) or not e.heading.strip():
                refused.append(f"Group under '{e.heading}': needs a heading and at least two known sections.")
                continue
            if any(m.parent_id for m in members):  # type: ignore[union-attr]
                refused.append(f"Group under '{e.heading}': only top-level sections can be grouped.")
                continue
            groups += 1
            gid = f"G{groups}"
            first = min(secs.index(m) for m in members)  # type: ignore[arg-type]
            secs.insert(
                first,
                DesignedSection(
                    id=gid,
                    parent_id="",
                    heading=e.heading.strip(),
                    origin="added",
                    template_id="",
                    rfp_ref="",
                    section_kind="other",
                    purpose="Brings together the RFP's short required items.",
                    requirement_ids=[],
                    qa_ids=[],
                    criteria_ids=[],
                    change_ids=[],
                ),
            )
            for m in members:
                m.parent_id = gid  # type: ignore[union-attr]
            applied.append(f"Grouped {len(members)} sections under '{e.heading.strip()}'{why}")
        elif e.action == "same_as":
            d, target = (find(e.section_ids[0]) if e.section_ids else None), find(e.target_id)
            if d is None or target is None or d.id == target.id:
                refused.append(f"Point {e.section_ids} to '{e.target_id}': unknown section.")
                continue
            below = _descendants(secs, d.id)
            if target in below:
                refused.append(f"Point '{d.heading}' to '{target.heading}': it is inside it.")
                continue
            if any(x.origin == "rfp" for x in below):
                refused.append(f"Point '{d.heading}' to '{target.heading}': it contains other RFP-required sections.")
                continue
            moved = [r for x in [d, *below] for r in x.requirement_ids]
            target.requirement_ids += [r for r in moved if r not in target.requirement_ids]
            target.qa_ids += [q for x in [d, *below] for q in x.qa_ids if q not in target.qa_ids]
            target.criteria_ids += [c for x in [d, *below] for c in x.criteria_ids if c not in target.criteria_ids]
            target.change_ids += [c for x in [d, *below] for c in x.change_ids if c not in target.change_ids]
            d.requirement_ids, d.qa_ids, d.criteria_ids, d.change_ids = [], [], [], []
            secs = [x for x in secs if x not in below]
            pointers[d.id] = target.id
            applied.append(
                f"'{d.heading}' now points to '{target.heading}'"
                + (f" ({len(moved)} requirement(s) moved there)" if moved else "")
                + why
            )
        elif e.action == "remove":
            d = find(e.section_ids[0]) if e.section_ids else None
            if d is None:
                refused.append(f"Remove {e.section_ids}: unknown section.")
                continue
            below = _descendants(secs, d.id)
            if d.origin == "rfp" or any(x.origin == "rfp" for x in below):
                refused.append(f"Remove '{d.heading}': the RFP requires it.")
                continue
            moved = [r for x in [d, *below] for r in x.requirement_ids]
            parent = find(d.parent_id)
            if moved and parent is None:
                refused.append(f"Remove '{d.heading}': it answers {', '.join(moved)} and has no parent to take them.")
                continue
            if parent is not None:
                parent.requirement_ids += [r for r in moved if r not in parent.requirement_ids]
            secs = [x for x in secs if x is not d and x not in below]
            applied.append(f"Removed '{d.heading}'{why}")
    # A pointer whose target was removed later points nowhere: write it instead.
    ids = {d.id for d in secs}
    for k, v in list(pointers.items()):
        if k not in ids or v not in ids:
            pointers.pop(k)
            refused.append(f"Pointer from '{k}' dropped: a later edit removed one of its sections.")
    return OutlineDesign(sections=secs, notes=design.notes), pointers, applied, refused


def check_picks(
    review: PlanReview, lib: Library, section_ids: set[str], references: int
) -> tuple[list[PersonChoice], list[ProjectChoice], dict[str, list[str]], list[str]]:
    refused: list[str] = []
    team: list[PersonChoice] = []
    for c in review.team:
        p = lib.person(c.person_id)
        if p is None or not p.approved:
            refused.append(f"Team: '{c.person_id}' is not an approved library card.")
        elif not p.available:
            refused.append(f"Team: {p.name} is marked unavailable.")
        elif any(t.person_id == p.id for t in team):
            continue
        elif len(team) >= MAX_TEAM:
            refused.append(f"Team: {p.name} left out — at most {MAX_TEAM} people.")
        else:
            team.append(c)
    projects: list[ProjectChoice] = []
    for c in review.projects:
        j = lib.project(c.project_id)
        if j is None or not j.approved:
            refused.append(f"Projects: '{c.project_id}' is not an approved library card.")
        elif any(x.project_id == j.id for x in projects):
            continue
        elif len(projects) >= references:
            refused.append(f"Projects: {j.client} ({j.id}) left out — {references} wanted.")
        else:
            projects.append(c)
    evidence: dict[str, list[str]] = {}
    for ev in review.section_evidence:
        if ev.section_id not in section_ids:
            refused.append(f"Evidence for unknown section '{ev.section_id}' ignored.")
            continue
        ok = [i for i in ev.project_ids if (j := lib.project(i)) is not None and j.approved][:3]
        if ok:
            evidence.setdefault(ev.section_id, [])
            evidence[ev.section_id] += [i for i in ok if i not in evidence[ev.section_id]]
    return team, projects, evidence, refused


class PlanReviewStage:
    name = "plan_review"
    title = "AI review of the outline; pick the team and past projects"
    output_model = PlanReviewResult

    def run(self, ctx: PipelineContext) -> PlanReviewResult:
        # Imported here: plan.py imports this module's result type.
        from proposal_builder.pipeline.stages.plan import code_picks, references_wanted, wanted_work_types

        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        outline: OutlineResult = ctx.outputs["outline"]
        qa = clarifications(ctx.outputs.get("ingest"))
        template = applicable(ctx.config.template, smap, qa)
        used = {d.template_id for d in outline.design.sections if d.template_id}
        # Unused top-level sections, and subsections whose template parent is in the outline. When
        # the RFP prescribes the structure, only the additions it allows (contents, resumes).
        unused = [t for t in template if t.id not in used and (not t.parent or t.parent in used)]
        if prescribed(smap):
            allowed = extras_allowed(ctx.config.template, smap)
            unused = [t for t in template if t.id not in used and t.id in allowed]
        wanted = wanted_work_types(ctx, smap)
        n = references_wanted(smap)
        staff, picks = code_picks(ctx, smap, wanted, n)
        prompt = load_prompt(ctx.settings.prompts_dir, self.name)
        user = render_input(
            smap,
            outline.design,
            unused,
            ctx.library,
            wanted,
            n,
            ([f"{a.person_id} ({a.name})" for a in staff], [f"{p.project_id} ({p.client})" for p in picks]),
        )
        review = ctx.llm.call(
            self.name, PlanReview, system=prompt.text, user=user, meta={"item": "plan review", "prompt": prompt.provenance()}
        )
        empty_notes: list[str] = []
        if not review.team or not review.projects:
            # GVI, Nov 2026: an 87-token "placeholder" answer with no picks, and the plan quietly fell
            # back to keyword picks. Ask once more; if it's still empty, say so where people look.
            trace_event("plan_review", "empty-answer-retry", level="warn", team=len(review.team), projects=len(review.projects))
            review = ctx.llm.call(
                self.name,
                PlanReview,
                system=prompt.text,
                user=user,
                meta={"item": "plan review (again)", "prompt": prompt.provenance()},
            )
            missing = [w for w, got in (("team", review.team), ("past projects", review.projects)) if not got]
            if missing:
                empty_notes.append(
                    f"The plan reviewer picked no {' and no '.join(missing)}, twice: the keyword rule chose them "
                    "instead — check them at the plan approval."
                )
                trace_event("plan_review", "empty-answer", level="warn", missing=missing)
        design, pointers, applied, refused = apply_edits(outline.design, review.edits, unused, qa)
        design, fixes = fix_design(design, smap, ctx.config.template, qa)
        refused += [f"Repaired by code after the edits: {f}" for f in fixes]
        team, projects, evidence, more = check_picks(review, ctx.library, {d.id for d in design.sections}, n)
        refused += more
        result = PlanReviewResult(
            design=design,
            team=team,
            projects=projects,
            section_projects=evidence,
            pointers=pointers,
            changes=applied,
            refused=refused,
            notes=[*empty_notes, *review.notes],
            prompt=prompt.provenance(),
        )
        trace_stage(
            self.name,
            result,
            edits_applied=len(applied),
            refused=len(refused),
            team=len(team),
            projects=len(projects),
            sections_with_evidence=len(evidence),
            pointers=len(pointers),
        )
        if refused:
            trace_event(self.name, "review-items-refused", level="warn", count=len(refused), items=refused[:40])
        return result
