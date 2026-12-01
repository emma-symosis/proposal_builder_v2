"""Step 4 — plan the proposal. No AI: code decides, a person approves.

- **Outline from Step 4a**: the RFP's required sections (their headings, labels and
  order) inside the house template. Code adds one subsection per selected past project
  (under past performance) and per person (under the team). A table of contents and the
  requirements table are generated, not written; if the outline has no requirements table,
  one is added as an appendix.
- **Word budget per section** from config/budgets.yaml: the page limit × words per page,
  or the default for the type of proposal, shared out by the typical size of each kind of
  section (references and bios scale with how many are included).
- **Picks**: the team and past projects chosen by the Step 4b reviewer (each with its
  reason), plus the projects each experience-type section should cite. Without a review
  (older runs), a keyword rule picks them: past projects with the same work, industry,
  recency, reference and fee; people covering each type of work, plus a manager. People
  can change picks and hours at the approval.
- **Pointer sections**: a required section the reviewer found repeating another prints one
  line saying where it is answered, instead of being written twice.
- **Package list**: the forms and attachments to submit, matched to sample reports.
- **Human inputs** raised now, with due dates: price, signatures, missing fees,
  references that haven't agreed.
"""

from __future__ import annotations

import re
from datetime import date

from proposal_builder.library.search import detect_work_types, guess_industries, rank_people, rank_projects
from proposal_builder.models.library import MethodNote
from proposal_builder.models.proposal import (
    DesignedSection,
    HumanInput,
    OutlineResult,
    PackageItem,
    Plan,
    PlannedSection,
    PlanReviewResult,
    ProjectPick,
    StaffAssignment,
)
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext, working_days_before
from proposal_builder.pipeline.clarifications import clarifications
from proposal_builder.pipeline.stages.outline import _key, applicable, default_design
from proposal_builder.pipeline.stages.qualify import entry_deadline

DEFAULT_REFERENCES = 3
# A figure takes about half a page; under a page limit it uses up that many words of the budget.
WORDS_PER_FIGURE = 140
_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_REF_COUNT = re.compile(r"\b(\d|one|two|three|four|five|six)\b(?:\s*\(\d\))?[^.]{0,40}?\breferences?\b", re.I)


def references_wanted(smap: SolicitationMap) -> int:
    for r in smap.requirements:
        m = _REF_COUNT.search(r.quote)
        if m:
            word = m.group(1).lower()
            return int(word) if word.isdigit() else _NUMBER_WORDS[word]
    return DEFAULT_REFERENCES


def rfp_text_for_matching(smap: SolicitationMap) -> str:
    parts = [smap.solicitation_title, *[f"{r.quote} {r.summary}" for r in smap.requirements]]
    # Section headings and their "must contain" lists often name the work (e.g. Iowa State's specifications).
    parts += [f"{o.heading} {' '.join(o.required_content)}" for o in smap.outline]
    parts += [f"{f.number} {f.what}" for f in smap.scope_facts]
    return "\n".join(parts)


def wanted_work_types(ctx: PipelineContext, smap: SolicitationMap) -> dict[str, int]:
    """The types of work the RFP asks for, with how often each is mentioned."""
    wanted = detect_work_types(rfp_text_for_matching(smap), ctx.work_types)
    # A single passing mention ("must not be our current MSSP") isn't work the RFP asks for.
    if any(v >= 2 for v in wanted.values()):
        wanted = {k: v for k, v in wanted.items() if v >= 2}
    # Minor types (under a quarter of the main type's mentions) don't drive the team or references.
    if wanted:
        top = max(wanted.values())
        wanted = {k: v for k, v in wanted.items() if v >= top / 4}
    return wanted


def industries_of(smap: SolicitationMap) -> list[str]:
    return guess_industries(f"{smap.client_name} {smap.solicitation_title} {rfp_text_for_matching(smap)[:20000]}")


def code_picks(
    ctx: PipelineContext, smap: SolicitationMap, wanted: dict[str, int], n: int
) -> tuple[list[StaffAssignment], list[ProjectPick]]:
    """The keyword rule's team and projects: the fallback, and a starting point for the reviewer."""
    return pick_staff(ctx, wanted, rfp_text_for_matching(smap), None), code_projects(ctx, smap, wanted, n)


def code_projects(ctx: PipelineContext, smap: SolicitationMap, wanted: dict[str, int], n: int) -> list[ProjectPick]:
    return [
        ProjectPick(project_id=p.id, client=p.title, reasons=p.reasons)
        for p in rank_projects(ctx.library, wanted, industries_of(smap), date.today())[:n]
    ]


def pick_staff(
    ctx: PipelineContext, wanted: dict[str, int], rfp_text: str, overrides: dict[str, int] | None
) -> list[StaffAssignment]:
    lib = ctx.library
    if overrides:
        out = []
        for pid, hours in overrides.items():
            p = lib.person(pid)
            if p is None:
                trace_event("plan", "unknown-person-in-approval", level="warn", person=pid)
                continue
            out.append(
                StaffAssignment(person_id=pid, name=p.name, role=p.title, hours=int(hours), reasons=["chosen at plan approval"])
            )
        return out
    ranked = [r for r in rank_people(lib, wanted, rfp_text) if r.score > 0]
    chosen: dict[str, StaffAssignment] = {}
    # Cover each type of work the RFP asks for, most-mentioned first.
    for wt in sorted(wanted, key=lambda w: -wanted[w]):
        if any(wt in (lib.person(pid).work_types if lib.person(pid) else []) for pid in chosen):  # type: ignore[union-attr]
            continue
        for r in ranked:
            p = lib.person(r.id)
            if p and p.available and wt in p.work_types and r.id not in chosen:
                chosen[r.id] = StaffAssignment(
                    person_id=p.id, name=p.name, role=p.title, hours=p.default_hours, reasons=r.reasons
                )
                break
    # Every engagement gets a manager / single point of contact if the library has one.
    manager = next((p for p in lib.people if p.approved and p.available and "manager" in p.title.lower()), None)
    if manager and manager.id not in chosen:
        chosen[manager.id] = StaffAssignment(
            person_id=manager.id,
            name=manager.name,
            role=manager.title,
            hours=manager.default_hours,
            reasons=["engagement manager / single point of contact"],
        )
    return list(chosen.values())


_STOP = {"with", "from", "that", "this", "your", "their", "will", "each", "into", "based", "approach", "plan", "methodology"}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _STOP}


def methods_for(ctx: PipelineContext, about: str, methods: list[MethodNote]) -> list[str]:
    """For one of several methodology subsections: only the method notes for the (at most two)
    types of work it is about (its heading, purpose and requirements). With no type of work named, the one
    method whose title shares at least two words with it, else none — never all of them, so
    eleven writers don't each retell the same six methods."""
    found = detect_work_types(about, ctx.work_types)
    # A subsection naming many tools ("Technology Integration") touches every type of work;
    # keep the two it is most about.
    top = sorted((w for w in found if any(m.work_type == w for m in methods)), key=lambda w: -found[w])[:2]
    hit = [m.id for m in methods if m.work_type in top]
    if hit:
        return hit
    words = _words(about)
    best = max(methods, key=lambda m: len(_words(m.title) & words), default=None)
    return [best.id] if best is not None and len(_words(best.title) & words) >= 2 else []


def expected_figures(plan_sections: list[PlannedSection], staff: list[StaffAssignment], projects: list[ProjectPick]) -> int:
    """How many figures pipeline/figures.py will most likely draw (a timeline is assumed for a schedule)."""
    kinds = {s.section_kind for s in plan_sections if s.mode == "write"}
    team = bool({"team", "staff_bio"} & kinds) and bool(staff)
    n = int(team) + int(bool({"past_performance", "reference_entry"} & kinds) and bool(projects)) + int("schedule" in kinds)
    n += int(any(s.scope_fact_ids for s in plan_sections))
    return n + int(team and len(staff) >= 2 and all(a.hours > 0 for a in staff))


def budgets_for(
    ctx: PipelineContext, smap: SolicitationMap, sections: list[PlannedSection], figures: int = 0
) -> tuple[int, str, list[str]]:
    b = ctx.config.budgets
    warnings: list[str] = []
    if smap.rules.page_limit_pages > 0:
        total, basis = (
            b.words_for_pages(smap.rules.page_limit_pages),
            f"{smap.rules.page_limit_pages}-page limit × {b.words_per_page} words",
        )
        if figures:
            total -= figures * WORDS_PER_FIGURE
            basis += f", less {figures} figure(s) × {WORDS_PER_FIGURE} words"
    else:
        pt = b.proposal_types.get(smap.proposal_type)
        if pt and pt.default_total_words:
            total, basis = pt.default_total_words, f"no page limit — default for {pt.label}"
        elif pt and pt.words_per_item:
            items = sum(1 for r in smap.requirements if r.kind == "narrative")
            total, basis = pt.words_per_item.max * max(items, 1), f"{items} questions × {pt.words_per_item.max} words"
        else:
            total, basis = 6000, "no page limit and no default for this type — 6,000 words"
            warnings.append(f"No budget configured for proposal type '{smap.proposal_type}'.")

    narrative = {r.id for r in smap.requirements if r.kind == "narrative"}
    # When the outline splits the approach into several methodology subsections, each is sized
    # by the RFP questions it answers, like any other section — not by the method count (GVI,
    # Nov 2026: 11 subsections × 6 methods each put every one at a 1,500-word minimum).
    single_methodology = sum(1 for s in sections if s.mode == "write" and s.section_kind == "methodology_workstream") == 1

    def multiplier(s: PlannedSection) -> int:
        if s.section_kind == "reference_entry":
            return max(1, len(s.project_ids))
        if s.section_kind == "staff_bio":
            return max(1, len(s.person_ids))
        if s.section_kind == "methodology_workstream" and single_methodology:
            # One "Our Approach" section covering every type of work: room for each method.
            return max(1, len(s.method_ids))
        # A section answering many separate questions needs room for each (Iowa State: 12
        # specifications in one section got 320 words). Every two questions add a section's worth.
        return max(1, (sum(1 for i in s.requirement_ids if i in narrative) + 1) // 2)

    writable = [s for s in sections if s.mode == "write"]
    ranges = {s.key: b.section_kinds.get(s.section_kind, b.section_kinds["other"]) for s in writable}
    weights = {s.key: (ranges[s.key].min + ranges[s.key].max) / 2 * multiplier(s) for s in writable}
    factor = total / sum(weights.values()) if weights else 0
    for s in writable:
        lo, hi = ranges[s.key].min * multiplier(s), ranges[s.key].max * multiplier(s)
        s.budget_words = int(min(max(weights[s.key] * factor, lo), hi) // 10 * 10)
    planned = sum(s.budget_words for s in writable)
    if planned > total * (1 + b.overrun_tolerance):
        warnings.append(f"Sections need at least {planned:,} words but the budget is {total:,} — the outline may not fit.")
        trace_event("plan", "outline-over-budget", level="warn", planned_words=planned, budget_words=total)
    return total, basis, warnings


class PlanStage:
    name = "plan"
    title = "Plan: one subsection per project and person, word budgets, picks from the library"
    output_model = Plan

    @staticmethod
    def _sections(
        ctx: PipelineContext,
        smap: SolicitationMap,
        design: list[DesignedSection],
        projects: list[ProjectPick],
        staff: list[StaffAssignment],
        methods: list[MethodNote],
        wanted: dict[str, int],
        warnings: list[str],
        evidence: dict[str, list[str]] | None = None,
        pointers: dict[str, str] | None = None,
    ) -> list[PlannedSection]:
        lib = ctx.library
        required = {_key(o.heading): o for o in smap.outline}
        scope_ids = list(range(len(smap.scope_facts)))
        standards = [x.id for x in lib.standard_sections if x.approved]
        evidence, pointers = evidence or {}, pointers or {}
        # With a separate detailed-bios section (the Starter Kit's appendix), the team section
        # gives each person a short bio only.
        detailed_bios = any(d.section_kind == "staff_bio" and d.id not in pointers for d in design)
        sections: list[PlannedSection] = []
        key_of: dict[str, str] = {}  # outline section id → planned key
        number_of: dict[str, str] = {}
        level_of: dict[str, int] = {}
        children: dict[str, int] = {}
        described: dict[str, str] = {}  # project id → number of the section that writes it up in full
        reqs = {r.id: r for r in smap.requirements}
        several_methodology = sum(1 for d in design if d.section_kind == "methodology_workstream" and d.id not in pointers) > 1
        top = 0

        def place(parent: str) -> tuple[str, int]:
            nonlocal top
            if parent in number_of:
                children[parent] = children.get(parent, 0) + 1
                return f"{number_of[parent]}.{children[parent]}", level_of[parent] + 1
            top += 1
            return str(top), 1

        def add(**kw: object) -> PlannedSection:
            s = PlannedSection(key=f"S{len(sections) + 1:02d}", **kw)  # type: ignore[arg-type]
            if s.mode == "write":
                example = next(
                    (e for e in lib.examples if e.section_kind == s.section_kind and e.source_proposal not in ctx.held_out),
                    None,
                )
                s.example_id = example.id if example else ""
            sections.append(s)
            return s

        def work_label(work_types: list[str]) -> str:
            wt = next((w for w in work_types if w in wanted), work_types[0] if work_types else "")
            known = ctx.work_types.work_types.get(wt)
            return known.label if known else ""

        has_children = {d.parent_id for d in design if d.parent_id}
        for d in design:
            number, level = place(d.parent_id)
            number_of[d.id], level_of[d.id] = number, level
            kind = d.section_kind
            if kind == "other" and d.origin == "house" and d.id in has_children and not d.requirement_ids:
                # A grouping heading ("Appendices", "Scope and Technical Approach"): a sentence or two.
                kind = "group_intro"
            if kind == "requirements_matrix" and d.requirement_ids:
                # A section with requirements to answer is written, even when it is labelled a
                # matrix because the client's form is a table. Iowa State, Nov 2026: "Required
                # Specifications" (12 requirements) became the checklist and was never written.
                kind = "other"
                warnings.append(
                    f"Section '{d.heading}' was labelled a requirements matrix but has "
                    f"{len(d.requirement_ids)} requirements to answer: it will be written."
                )
            mode = (
                "pointer"
                if d.id in pointers
                else "toc"
                if re.search(r"table of contents", d.heading, re.I)
                else "matrix"
                if kind == "requirements_matrix"
                else "write"
            )
            o = required.get(_key(d.heading)) if d.origin == "rfp" else None
            s = add(
                number=number,
                heading=d.heading,
                level=level,
                rfp_ref=d.rfp_ref,
                section_kind=kind,
                required_by_rfp=d.origin == "rfp",
                origin=d.origin,
                purpose=d.purpose,
                mode=mode,
                write_last=kind in ("cover_letter", "executive_summary"),
                requirement_ids=list(d.requirement_ids),
                required_content=list(o.required_content) if o else [],
                qa_ids=list(d.qa_ids),
                criteria_ids=list(d.criteria_ids),
                change_ids=list(d.change_ids),
            )
            key_of[d.id] = s.key
            if mode == "pointer":
                continue
            if kind in ("reference_entry", "past_performance"):
                s.project_ids = [p.project_id for p in projects]
            elif kind in ("staff_bio", "schedule", "team"):
                s.person_ids = [a.person_id for a in staff]
            if kind == "methodology_workstream":
                if several_methodology:
                    about = " ".join(
                        [d.heading, d.purpose, *(f"{r.summary} {r.quote}" for i in d.requirement_ids if (r := reqs.get(i)))]
                    )
                    s.method_ids = methods_for(ctx, about, methods)
                else:
                    s.method_ids = [m.id for m in methods]
            if kind == "governance":
                s.standard_ids = standards
            if kind in ("understanding", "methodology_workstream", "assumptions", "schedule", "executive_summary", "pricing"):
                s.scope_fact_ids = scope_ids
            # Projects the reviewer said this section's writer should cite as proof.
            s.project_ids += [i for i in evidence.get(d.id, []) if i not in s.project_ids]

            # One subsection per selected past project and per person, as in the submitted proposals.
            if kind == "past_performance" and mode == "write":
                for p in projects:
                    j = lib.project(p.project_id)
                    if j is None:
                        continue
                    label = work_label(j.work_types)
                    number, level = place(d.id)
                    heading = f"{j.client} — {label}" if label else j.client
                    if j.id in described:
                        # A second past-performance section (e.g. the RFP's "Reference Letters" after its
                        # "Project Experience") gets a short reference entry, not the same write-up again.
                        add(
                            number=number,
                            heading=heading,
                            level=level,
                            section_kind="reference_summary",
                            required_by_rfp=False,
                            origin="expanded",
                            purpose=f"Reference for the {j.client} work, which section {described[j.id]} describes.",
                            project_ids=[j.id],
                            criteria_ids=list(d.criteria_ids),
                        )
                        continue
                    described[j.id] = number
                    add(
                        number=number,
                        heading=heading,
                        level=level,
                        section_kind="past_performance_entry",
                        required_by_rfp=False,
                        origin="expanded",
                        purpose=f"What Symosis did for {j.client}, and its relevance to {smap.client_name or 'this client'}.",
                        project_ids=[j.id],
                        criteria_ids=list(d.criteria_ids),
                    )
            if kind == "team" and mode == "write":
                for a in staff:
                    number, level = place(d.id)
                    client = smap.client_name or "this client"
                    add(
                        number=number,
                        heading=f"{a.name} — {a.role}",
                        level=level,
                        section_kind="staff_summary" if detailed_bios else "staff_bio",
                        required_by_rfp=False,
                        origin="expanded",
                        purpose=(
                            f"{a.name}'s responsibilities for {client}, relevant experience, certifications and a short bio "
                            "(the detailed bio is in the appendices)."
                            if detailed_bios
                            else f"{a.name}'s background, and responsibilities for {client}."
                        ),
                        person_ids=[a.person_id],
                        criteria_ids=list(d.criteria_ids),
                    )

        by_key = {s.key: s for s in sections}
        for sid, target in pointers.items():
            if sid in key_of:
                by_key[key_of[sid]].points_to = key_of.get(target, "")
        if not any(s.mode == "matrix" for s in sections):
            add(
                number="Appendix A",
                heading="Compliance Matrix",
                level=1,
                section_kind="requirements_matrix",
                required_by_rfp=False,
                origin="house",
                mode="matrix",
            )
        if not any(s.scope_fact_ids for s in sections) and scope_ids:
            first = next((s for s in sections if s.mode == "write"), None)
            if first:
                first.scope_fact_ids = scope_ids
        # What each section's writer must not say: every limit on the projects it cites, in one list.
        for s in sections:
            s.must_not_claim = list(dict.fromkeys(c for jid in s.project_ids if (j := lib.project(jid)) for c in j.may_not_claim))
        return sections

    def run(self, ctx: PipelineContext) -> Plan:
        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        memo = ctx.outputs.get("qualify")
        lib, overrides = ctx.library, ctx.overrides
        review: PlanReviewResult | None = ctx.outputs.get("plan_review")
        wanted = wanted_work_types(ctx, smap)
        industries = industries_of(smap)
        due = working_days_before(entry_deadline(smap))
        warnings: list[str] = []

        # Past projects.
        if overrides.get("projects"):
            projects = []
            for pid in overrides["projects"]:
                j = lib.project(pid)
                if j:
                    projects.append(ProjectPick(project_id=pid, client=j.client, reasons=["chosen at plan approval"]))
        else:
            n = references_wanted(smap)
            if review and review.projects:
                projects = [
                    ProjectPick(project_id=c.project_id, client=lib.project(c.project_id).client, reasons=[c.reason])  # type: ignore[union-attr]
                    for c in review.projects
                ]
            else:
                projects = code_projects(ctx, smap, wanted, n)
                if review is not None:
                    warnings.append(
                        "The plan reviewer picked no past projects: these are the keyword rule's picks — please check them."
                    )
            if len(projects) < n:
                warnings.append(f"The RFP wants {n} references; only {len(projects)} suitable approved projects were found.")

        if overrides.get("staff_hours"):
            staff = pick_staff(ctx, wanted, "", overrides["staff_hours"])
        elif review and review.team:
            staff = [
                StaffAssignment(
                    person_id=c.person_id,
                    name=p.name,
                    role=p.title,
                    hours=p.default_hours,
                    reasons=[f"{c.role}: {c.reason}" if c.role else c.reason],
                )
                for c in review.team
                if (p := lib.person(c.person_id)) is not None
            ]
        else:
            staff = pick_staff(ctx, wanted, rfp_text_for_matching(smap), None)
            if review is not None:
                warnings.append("The plan reviewer picked no team: this is the keyword rule's team — please check it.")
        covered = {w for s in staff for w in (lib.person(s.person_id).work_types if lib.person(s.person_id) else [])}  # type: ignore[union-attr]
        for wt in wanted:
            if wt not in covered:
                warnings.append(f"No available person in the library covers: {ctx.work_types.work_types[wt].label}")
        methods = [m for m in lib.methods if m.work_type in wanted]
        for wt in wanted:
            if not any(m.work_type == wt for m in methods):
                warnings.append(f"No method note in the library for: {ctx.work_types.work_types[wt].label}")

        # Sections, from the outline (Step 4a): the RFP's required structure inside the house template.
        outline: OutlineResult | None = ctx.outputs.get("outline")
        if review is not None:
            design = review.design.sections
        elif outline is None:  # a run saved before Step 4a existed
            qa = clarifications(ctx.outputs.get("ingest"))
            design = default_design(smap, applicable(ctx.config.template, smap, qa), qa).sections
        else:
            design = outline.design.sections
        sections = self._sections(
            ctx,
            smap,
            design,
            projects,
            staff,
            methods,
            wanted,
            warnings,
            evidence=review.section_projects if review else None,
            pointers=review.pointers if review else None,
        )
        total, basis, budget_warnings = budgets_for(ctx, smap, sections, expected_figures(sections, staff, projects))
        warnings += budget_warnings

        # What to submit besides the document.
        package: list[PackageItem] = []
        for r in smap.requirements:
            if r.kind in ("form", "attachment"):
                report = ""
                if re.search(r"sample|report|deliverable", f"{r.quote} {r.summary}", re.I):
                    match = next(
                        (x for x in lib.sample_reports if x.approved_for_release and set(x.work_types) & set(wanted)), None
                    )
                    report = match.id if match else ""
                package.append(PackageItem(requirement_id=r.id, kind=r.kind, what=r.summary, sample_report_id=report))

        # Things only people can supply.
        inputs = list(memo.human_inputs) if memo else []
        seen = {h.item.lower() for h in inputs}

        def need(item: str, why: str, role: str) -> None:
            if item.lower() not in seen:
                seen.add(item.lower())
                inputs.append(HumanInput(item=item, why=why, owner_role=role, due=due))  # type: ignore[arg-type]

        def already_raised(role: str, rid: str) -> bool:
            # Step 3 may already have asked for the same thing in its own words ("Price for the price form", R4).
            return any(h.owner_role == role and re.search(rf"\b{re.escape(rid)}\b", h.why) for h in inputs)

        for r in smap.requirements:
            if r.kind == "pricing" and r.mandatory and already_raised("pricing", r.id):
                continue
            if r.kind == "pricing" and r.mandatory:
                need(f"Price: {r.summary}", f"{r.id} {r.rfp_ref}".strip(), "pricing")
            if r.kind == "form" and r.mandatory:
                need(f"Complete and sign: {r.summary}", f"{r.id} {r.rfp_ref}".strip(), "signatory")
        for p in projects:
            j = lib.project(p.project_id)
            if j and (j.reference is None or j.reference.consent_date is None):
                need(f"Reference permission: {j.client}", "picked as a reference; the client hasn't agreed", "references")
            if j and j.fee_usd is None:
                need(f"Contract fee for {j.client}", "references often must state the budget", "finance")
        if staff:
            need("Confirm team and hours", f"{sum(a.hours for a in staff)} hours planned from library defaults", "staffing")
        if lib.is_test_data:
            warnings.append(f"Planned from {lib.test_label} — test output only.")

        plan = Plan(
            sections=sections,
            total_budget_words=total,
            budget_basis=basis,
            work_types=wanted,
            industries=industries,
            staff=staff,
            projects=projects,
            package=package,
            human_inputs=inputs,
            warnings=warnings,
            held_out=sorted(ctx.held_out),
        )
        trace_stage(
            self.name,
            plan,
            sections=len(sections),
            budget_words=total,
            planned_words=sum(s.budget_words for s in sections),
            staff=len(staff),
            projects=len(projects),
            warnings=len(warnings),
        )
        for w in warnings:
            trace_event(self.name, "plan-warning", level="warn", message=w)
        return plan
