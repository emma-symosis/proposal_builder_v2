"""Step 4a — design the proposal's outline.

Step 2 records only the structure the RFP *requires*. This step builds the whole proposal
around it: the RFP's required sections keep their headings, labels and order, and the house
template (config/proposal_template.yaml — the structure of Symosis's submitted proposals)
supplies the rest: executive summary, requirements at a glance, understanding, company
overview, past performance, team, approach, work plan, governance, references, pricing
terms. One Claude call decides how the two fit together, where each requirement is
answered, and which Q&A answers each section must reflect.

The call is given Step 2's summary of the RFP *and the RFP text itself*, so it can check
how the RFP words and orders its required response (Step 2's reading is the starting point,
not the only source).

**Two cases** (decided 2026-11-30 from seven November drafts: wherever the RFP prescribes a
structure, the drafts follow it and add no house sections):
- **The RFP prescribes a structure**: only the RFP's sections, in its order. House content
  (understanding, approach detail, governance…) appears only as a subsection *inside* the RFP
  section it fits, and is left out when it fits none. The only additions: a table of
  contents (when the RFP has none), resumes in an appendix (when the RFP asks for resumes
  without placing them), and the compliance matrix as an appendix (added by the plan).
- **The RFP prescribes nothing**: the house template (the Starter Kit's outline), as before.

Code then checks and repairs the answer, recording every repair:
- every RFP-required section is present, with its exact heading and label;
- house sections come from the template and are applicable to this RFP;
- every written-answer requirement is in exactly one section; unknown ids are dropped;
- Q&A ids exist; section kinds are known; nesting is at most three levels.

It runs after the bid decision (nothing is spent on a no-bid) and before the plan, which
adds one subsection per selected past project and person, and the word budgets. Both are
approved together at the plan approval.
"""

from __future__ import annotations

import re
from typing import Any, get_args

from proposal_builder.config.business import ProposalTemplate, TemplateSection
from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.proposal import DesignedSection, OutlineDesign, OutlineResult
from proposal_builder.models.rfp import IngestResult
from proposal_builder.models.solicitation import OutlineSection, SectionKind, SolicitationMap
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.clarifications import Clarification, clarifications
from proposal_builder.pipeline.stages.solicitation_map import render_input as render_rfp

KINDS: tuple[str, ...] = get_args(SectionKind)
KIND_MEANINGS = {
    "cover_letter": "transmittal / cover letter",
    "executive_summary": "executive summary",
    "understanding": "understanding of the requirement, the client's situation and clarifications",
    "compliance_summary": "short compliance statement",
    "company_overview": "company profile, capabilities, credentials",
    "reference_entry": "client references (contacts)",
    "past_performance": "past projects: code adds one subsection per selected project",
    "team": "proposed team: code adds one subsection per person",
    "staff_bio": "personnel qualifications / resumes required by the RFP",
    "methodology_workstream": "approach, methodology, technical response",
    "schedule": "work plan, schedule, availability",
    "governance": "governance, quality, information protection, escalation, change control",
    "pricing": "price form, pricing basis and terms, payment schedule",
    "assumptions": "assumptions",
    "requirements_matrix": "requirements table built by code (no writing)",
    "other": "anything else: a specification answer, a form, an acknowledgement",
}
# House sections that go before the RFP's own sections (the Starter Kit's front matter).
FRONT = ("contents", "executive_summary", "compliance_matrix", "company_overview", "past_performance")
# …and the ones that close the proposal, after the RFP's own sections (appendices, cost).
END = ("appendices", "pricing_terms")
_SAMPLES = re.compile(r"\bsamples?\b", re.I)
_RESUMES = re.compile(r"\bresumes?\b|résumés?|curricul(?:um|a) vitae|\bcvs?\b|\bbios?\b", re.I)
_TOC = re.compile(r"table of contents|\bcontents\b|checklist", re.I)


def prescribed(smap: SolicitationMap) -> bool:
    """True when the RFP sets the structure of the response."""
    return smap.response_outline_prescribed and bool(smap.outline)


def extras_allowed(template: ProposalTemplate, smap: SolicitationMap) -> set[str]:
    """House sections that may be added to an RFP-prescribed structure (top level): a contents
    page when the RFP has none, and a resumes appendix when the RFP asks for resumes but none of
    its sections holds them."""
    ids: set[str] = set()
    if not any(_TOC.search(o.heading) for o in smap.outline):
        ids.add("contents")
    asks = any(_RESUMES.search(f"{r.quote} {r.summary}") for r in smap.requirements)
    placed = any(o.section_kind == "staff_bio" or _RESUMES.search(o.heading) for o in smap.outline)
    if asks and not placed and template.get("detailed_bios"):
        ids |= {"appendices", "detailed_bios"}
    return ids


MAX_DEPTH = 3
_PAPERWORK = re.compile(r"reference|price|pricing|cost|fee|payment|form|certif|acknowledg|exception|attachment|appendix", re.I)


def _key(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())


def _ref(ref: str) -> str:
    return re.sub(r"[\s.()]", "", ref).upper()


def applicable(template: ProposalTemplate, smap: SolicitationMap, qa: list[Clarification]) -> list[TemplateSection]:
    """The template sections this RFP calls for (`include` rules)."""
    pricing = any(r.kind == "pricing" for r in smap.requirements)
    samples = any(_SAMPLES.search(f"{r.quote} {r.summary}") for r in smap.requirements)
    forms = any(r.kind == "form" for r in smap.requirements)
    out = []
    for t in template.sections:
        if t.include == "when_clarifications" and not (qa or smap.scope_facts):
            continue
        if t.include == "when_pricing" and not pricing:
            continue
        if t.include == "when_samples" and not samples:
            continue
        if t.include == "when_forms" and not forms:
            continue
        out.append(t)
    return out


# ── fallback: an outline built by code ──────────────────────────────────────────────────


def default_design(smap: SolicitationMap, sections: list[TemplateSection], qa: list[Clarification]) -> OutlineDesign:
    """Used when the AI answer can't be used, and by the tests to stand in for the AI.
    RFP-prescribed structure: the RFP's sections, with only the allowed additions (code can't
    judge where house content would fit, so none is nested). Otherwise: house front matter,
    the RFP's sections (if any), then the remaining house sections."""
    if prescribed(smap):
        from proposal_builder.config.business import ProposalTemplate

        allowed = extras_allowed(ProposalTemplate(sections=sections), smap)
        sections = [t for t in sections if t.id in allowed]
    # A section "labelled" a matrix that has requirements to answer is really an answer section
    # (Iowa State's "Required Specifications"), so it doesn't replace the requirements table.
    covered = {o.section_kind for o in smap.outline if o.section_kind not in ("other", "requirements_matrix")}
    if any(o.section_kind == "requirements_matrix" and not o.requirement_ids for o in smap.outline):
        covered.add("requirements_matrix")
    keep = [t for t in sections if t.kind not in covered]
    if any(re.search(r"table of contents", o.heading, re.I) for o in smap.outline):
        keep = [t for t in keep if t.id != "contents"]  # the RFP's own contents section is used
    required = {_key(o.heading) for o in smap.outline}
    keep = [t for t in keep if _key(t.heading) not in required]  # e.g. the RFP's own "Cost Proposal"
    keep_ids = {t.id for t in keep}
    keep = [t for t in keep if not t.parent or t.parent in keep_ids]
    # A grouping heading ("Appendices", "Scope and Technical Approach") whose subsections were
    # all left out isn't needed.
    parents = {t.parent for t in sections if t.parent}
    kept_parents = {t.parent for t in keep if t.parent}
    keep = [t for t in keep if not (t.id in parents and t.kind == "other" and t.id not in kept_parents)]
    all_qa = [c.id for c in qa]

    def house(t: TemplateSection) -> DesignedSection:
        return DesignedSection(
            id=t.id,
            parent_id=t.parent,
            heading=t.heading,
            origin="house",
            template_id=t.id,
            rfp_ref="",
            section_kind=t.kind,
            purpose=t.purpose,
            requirement_ids=[],
            qa_ids=all_qa if t.kind in ("understanding", "pricing") else [],
            criteria_ids=[],
            change_ids=[],
        )

    by_ref = {o.rfp_ref: f"R{i}" for i, o in enumerate(smap.outline, 1) if o.rfp_ref}
    rfp = [
        DesignedSection(
            id=f"R{i}",
            parent_id=by_ref.get(o.parent_rfp_ref, "") if o.parent_rfp_ref else "",
            heading=o.heading,
            origin="rfp",
            template_id="",
            rfp_ref=o.rfp_ref,
            section_kind=o.section_kind,
            purpose="",
            requirement_ids=list(o.requirement_ids),
            qa_ids=all_qa if o.section_kind == "pricing" else [],
            criteria_ids=[],
            change_ids=[],
        )
        for i, o in enumerate(smap.outline, 1)
    ]
    # A required transmittal letter and table of contents stay at the very front.
    lead = 0
    while lead < len(rfp) and (
        rfp[lead].section_kind == "cover_letter" or re.search(r"table of contents", rfp[lead].heading, re.I)
    ):
        lead += 1
    # The rest of the house sections (approach, work plan, governance…) go after the RFP's
    # answer sections but before its references, price, forms and other paperwork.
    tail = next(
        (
            i
            for i, d in enumerate(rfp)
            if i >= lead
            and not d.parent_id
            and (d.section_kind in ("reference_entry", "pricing") or _PAPERWORK.search(d.heading))
        ),
        len(rfp),
    )

    def at_end(t: TemplateSection) -> bool:
        return t.id in END or t.parent in END

    front = [house(t) for t in keep if t.id in FRONT]
    back = [house(t) for t in keep if t.id not in FRONT and not at_end(t)]
    end = [house(t) for t in keep if at_end(t)]
    out = rfp[:lead] + front + rfp[lead:tail] + back + rfp[tail:] + end
    note = (
        "Outline built by code: the RFP's prescribed structure, with only the allowed additions."
        if prescribed(smap)
        else "Outline built by code from the RFP's structure and the house template."
    )
    return OutlineDesign(sections=out, notes=[note])


# ── checks and repairs ──────────────────────────────────────────────────────────────────


def _match_required(o: OutlineSection, candidates: list[DesignedSection]) -> DesignedSection | None:
    if o.rfp_ref:
        hit = next((d for d in candidates if d.rfp_ref and _ref(d.rfp_ref) == _ref(o.rfp_ref)), None)
        if hit:
            return hit
    return next((d for d in candidates if _key(d.heading) == _key(o.heading)), None)


def fix_design(
    design: OutlineDesign, smap: SolicitationMap, template: ProposalTemplate, qa: list[Clarification]
) -> tuple[OutlineDesign, list[str]]:
    fixes: list[str] = []
    secs = [d.model_copy(deep=True) for d in design.sections]

    # Ids unique, parents known and listed first, kinds known.
    seen: set[str] = set()
    for i, d in enumerate(secs):
        if not d.id or d.id in seen:
            new = f"X{i + 1}"
            fixes.append(f"Section '{d.heading}': duplicate or empty id '{d.id}' renamed {new}.")
            d.id = new
        seen.add(d.id)
        if d.section_kind not in KINDS:
            fixes.append(f"Section '{d.heading}': unknown kind '{d.section_kind}' → other.")
            d.section_kind = "other"
    placed: set[str] = set()
    for d in secs:
        if d.parent_id and d.parent_id not in placed:
            fixes.append(f"Section '{d.heading}': parent '{d.parent_id}' not listed before it → top level.")
            d.parent_id = ""
        placed.add(d.id)
    parents = {d.id: d.parent_id for d in secs}

    def depth(sid: str) -> int:
        n = 1
        while parents.get(sid):
            sid, n = parents[sid], n + 1
        return n

    for d in secs:
        while d.parent_id and depth(d.id) > MAX_DEPTH:
            d.parent_id = parents.get(d.parent_id, "")
            parents[d.id] = d.parent_id
            fixes.append(f"Section '{d.heading}': nested too deep → moved up a level.")

    # House sections must come from the template.
    for d in secs:
        if d.origin == "house" and template.get(d.template_id) is None:
            fixes.append(f"Section '{d.heading}': unknown template id '{d.template_id}' → treated as added.")
            d.origin, d.template_id = "added", ""

    # When the RFP prescribes the structure, house content only lives inside an RFP section.
    if prescribed(smap):
        allowed = extras_allowed(template, smap)
        by_id = {d.id: d for d in secs}

        def inside_rfp(d: DesignedSection) -> bool:
            p = by_id.get(d.parent_id)
            while p is not None:
                if p.origin == "rfp":
                    return True
                p = by_id.get(p.parent_id)
            return False

        drop = {d.id for d in secs if d.origin == "house" and d.template_id not in allowed and not inside_rfp(d)}
        for d in secs:
            if d.parent_id in drop and d.id not in drop:
                if d.origin != "house":
                    # Keep an RFP or added section that was put under a dropped house section.
                    new_parent = by_id[d.parent_id].parent_id
                    while new_parent in drop:
                        new_parent = by_id[new_parent].parent_id
                    d.parent_id = new_parent
                else:
                    drop.add(d.id)
        for d in secs:
            if d.id in drop:
                fixes.append(
                    f"House section '{d.heading}' left out: the RFP prescribes the structure, "
                    "and it isn't inside any RFP section."
                )
        secs = [d for d in secs if d.id not in drop]

    # Every RFP-required section present, with its exact heading and label.
    used: set[str] = set()
    for o in smap.outline:
        free = [d for d in secs if d.id not in used]
        hit = _match_required(o, [d for d in free if d.origin == "rfp"]) or _match_required(o, free)
        if hit is None:
            parent = next((d.id for d in secs if o.parent_rfp_ref and _ref(d.rfp_ref) == _ref(o.parent_rfp_ref)), "")
            hit = DesignedSection(
                id=f"R{len(secs) + 1}",
                parent_id=parent,
                heading=o.heading,
                origin="rfp",
                template_id="",
                rfp_ref=o.rfp_ref,
                section_kind=o.section_kind,
                purpose="",
                requirement_ids=[],
                qa_ids=[],
                criteria_ids=[],
                change_ids=[],
            )
            secs.append(hit)
            fixes.append(f"Required section '{o.heading}' was missing → added.")
        elif hit.heading != o.heading or hit.rfp_ref != o.rfp_ref or hit.origin != "rfp":
            fixes.append(f"Required section '{o.heading}': heading/label restored to the RFP's.")
        hit.heading, hit.rfp_ref, hit.origin, hit.template_id = o.heading, o.rfp_ref, "rfp", ""
        used.add(hit.id)

    # Requirements: known ids, each in one section, every written answer placed.
    reqs = {r.id: r for r in smap.requirements}
    owner: dict[str, str] = {}
    for d in secs:
        kept = []
        for rid in d.requirement_ids:
            if rid not in reqs:
                fixes.append(f"Section '{d.heading}': unknown requirement '{rid}' dropped.")
            elif rid in owner:
                fixes.append(f"{rid} was in several sections → kept in the first only.")
            else:
                owner[rid] = d.id
                kept.append(rid)
        d.requirement_ids = kept
    by_heading = {_key(d.heading): d for d in secs}
    fallback = next(
        (d for d in secs if d.section_kind == "methodology_workstream"),
        next((d for d in secs if d.section_kind not in ("requirements_matrix", "executive_summary")), None),
    )
    for o in smap.outline:
        target = by_heading.get(_key(o.heading))
        for rid in o.requirement_ids:
            if rid in reqs and rid not in owner and target is not None:
                target.requirement_ids.append(rid)
                owner[rid] = target.id
                fixes.append(f"{rid} had no section → put in '{target.heading}', where the RFP's structure puts it.")
    for r in smap.requirements:
        if r.kind == "narrative" and r.id not in owner and fallback is not None:
            fallback.requirement_ids.append(r.id)
            owner[r.id] = fallback.id
            fixes.append(f"{r.id} had no section → put in '{fallback.heading}'.")

    # Q&A ids must exist.
    known = {c.id for c in qa}
    plain = {c.id.split("@")[0]: c.id for c in qa}
    for d in secs:
        ids = []
        for q in d.qa_ids:
            q = q.strip().upper()
            q = q if q.startswith("Q") else f"Q{q}"
            q = q if q in known else plain.get(q, "")
            if q and q not in ids:
                ids.append(q)
        if len(ids) < len(d.qa_ids):
            fixes.append(f"Section '{d.heading}': {len(d.qa_ids) - len(ids)} unknown or repeated Q&A id(s) dropped.")
        d.qa_ids = ids

    # Scoring-criterion (C1…) and later-change (L1…) ids must exist.
    for field, known_ids, what in (
        ("criteria_ids", smap.criteria_by_id(), "scoring criterion"),
        ("change_ids", smap.changes_by_id(), "later change"),
    ):
        for d in secs:
            given: list[str] = getattr(d, field)
            ids = list(dict.fromkeys(i.strip().upper() for i in given if i.strip().upper() in known_ids))
            if len(ids) < len(given):
                fixes.append(f"Section '{d.heading}': {len(given) - len(ids)} unknown or repeated {what} id(s) dropped.")
            setattr(d, field, ids)

    # Children directly after their parent, keeping the AI's order otherwise.
    ordered: list[DesignedSection] = []

    def add(parent: str) -> None:
        for d in secs:
            if d.parent_id == parent and d not in ordered:
                ordered.append(d)
                add(d.id)

    add("")
    return OutlineDesign(sections=ordered, notes=design.notes), fixes


# ── the AI's input ──────────────────────────────────────────────────────────────────────


def render_input(smap: SolicitationMap, template: list[TemplateSection], qa: list[Clarification]) -> str:
    rules = smap.rules
    lines = [
        "<rfp>",
        f"Client: {smap.client_name}" + (f" ({', '.join(smap.client_short_names)})" if smap.client_short_names else ""),
        f"Solicitation: {smap.solicitation_number} {smap.solicitation_title}".strip(),
        f"Proposal type: {smap.proposal_type}",
        f"Page limit: {rules.page_limit_pages or 'none stated'}"
        + (f" ({rules.page_limit_text})" if rules.page_limit_text else ""),
        f"Separate volumes: {', '.join(rules.volumes) or 'one document'}",
        "</rfp>",
        f'<required_structure prescribed="{str(smap.response_outline_prescribed).lower()}">',
    ]
    if smap.outline:
        for o in smap.outline:
            lines.append(
                f"- ref {o.rfp_ref or '—'} | {o.heading} | kind {o.section_kind}"
                + (f" | under {o.parent_rfp_ref}" if o.parent_rfp_ref else "")
                + (f" | requirements {', '.join(o.requirement_ids)}" if o.requirement_ids else "")
                + (f" | must contain: {'; '.join(o.required_content)}" if o.required_content else "")
            )
    else:
        lines.append("(The RFP prescribes no structure.)")
    lines += ["</required_structure>", "<requirements>"]
    lines += [
        f"- {r.id} | ref {r.rfp_ref or '—'} | {r.kind}{'' if r.mandatory else ' (optional)'} | {r.summary}"
        for r in smap.requirements
        if r.kind in ("narrative", "pricing")
    ]
    lines += ["</requirements>", "<scoring>"]
    lines += [
        f"- {cid} | {e.name}" + (f" ({e.weight_text})" if e.weight_text else "") for cid, e in smap.criteria_by_id().items()
    ] or ["(none stated)"]
    lines += ["</scoring>", "<later_changes>"]
    lines += [
        f"- {lid} | {c.topic}: {c.summary}" + ("" if c.resolved else " (unresolved)") for lid, c in smap.changes_by_id().items()
    ] or ["(none)"]
    lines += ["</later_changes>", "<clarifications>"]
    lines += [c.line(limit=220) for c in qa] or ["(none)"]
    lines += ["</clarifications>"]
    if prescribed(smap):
        from proposal_builder.config.business import ProposalTemplate

        allowed = extras_allowed(ProposalTemplate(sections=template), smap) if template else set()
        lines.append('<house_template mode="rfp_prescribes_structure">')
        lines += [
            f"- {t.id} | {t.heading} | kind {t.kind}"
            + (" | MAY BE ADDED" if t.id in allowed else " | only as a subsection inside the RFP section it fits; else leave out")
            + f" | {t.purpose}"
            for t in template
            if t.id in allowed or t.kind not in ("other", "requirements_matrix")
        ]
    else:
        lines.append('<house_template mode="rfp_prescribes_nothing">')
        lines += [
            f"- {t.id} | {t.heading} | kind {t.kind}"
            + (f" | under {t.parent}" if t.parent else "")
            + (" | drop first if space is tight" if t.include == "if_room" else "")
            + f" | {t.purpose}"
            for t in template
        ]
    lines += ["</house_template>", "<section_kinds>"]
    lines += [f"- {k}: {KIND_MEANINGS.get(k, k)}" for k in KINDS]
    lines.append("</section_kinds>")
    return "\n".join(lines)


class OutlineStage:
    name = "outline"
    title = "Design the outline: the RFP's required structure inside the house template"
    output_model = OutlineResult

    def run(self, ctx: PipelineContext) -> OutlineResult:
        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        ingest: IngestResult | None = ctx.outputs.get("ingest")
        qa = clarifications(ingest)
        template = applicable(ctx.config.template, smap, qa)
        prompt = load_prompt(ctx.settings.prompts_dir, self.name)
        user: list[dict[str, Any]] = [{"type": "text", "text": render_input(smap, template, qa)}]
        if ingest is not None:
            user.insert(0, {"type": "text", "text": f"<rfp_package>\n{render_rfp(ingest)}\n</rfp_package>"})
        design = ctx.llm.call(
            self.name,
            OutlineDesign,
            system=prompt.text,
            user=user,
            meta={"item": "outline", "prompt": prompt.provenance()},
        )
        fixes: list[str] = []
        if not design.sections:
            design = default_design(smap, template, qa)
            fixes.append("The AI returned no sections — used the outline built by code.")
        design, more = fix_design(design, smap, ctx.config.template, qa)
        fixes += more
        result = OutlineResult(design=design, fixes=fixes, prompt=prompt.provenance())
        trace_stage(
            self.name,
            result,
            sections=len(design.sections),
            house=sum(d.origin == "house" for d in design.sections),
            rfp=sum(d.origin == "rfp" for d in design.sections),
            added=sum(d.origin == "added" for d in design.sections),
            qa_assigned=len({q for d in design.sections for q in d.qa_ids}),
            qa_total=len(qa),
            fixes=len(fixes),
        )
        if fixes:
            trace_event(self.name, "outline-repaired", level="warn", count=len(fixes), items=fixes[:40])
        return result
