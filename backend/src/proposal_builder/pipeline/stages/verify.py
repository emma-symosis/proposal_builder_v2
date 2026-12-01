"""Step 7 — check the work, by something other than the writer.

1. **Code checks**: the same scorecard used on human proposals (structure, client focus,
   scope numbers, facts, leftover notes, hype, repeats, length), plus each section against
   its own word budget.
2. **A separate AI reviewer** grades every must-have requirement Met / Partly / Not met /
   Can't tell, quoting the proposal as proof (code checks the quote).
3. **A second AI reviewer reads the whole proposal** for what no single section shows:
   the same content written twice, sections that contradict each other, a clarification
   ignored (see pipeline/proposal_review.py). Each issue names the section to fix.
4. **One rewrite**: sections with requirements graded Not met or Partly met, or named by
   the whole-proposal reviewer, are rewritten once with all their feedback together,
   re-filled, and those requirements graded again.
5. The **requirements checklist** (compliance matrix) is computed from the plan and the
   grades — the writer never grades itself.
Everything still open goes on the team's to-do list.
"""

from __future__ import annotations

import re

from proposal_builder.llm import describe_failure
from proposal_builder.models.proposal import DraftResult, FilledProposal, OpenItem, Plan, VerifyResult
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.compliance_matrix import build_matrix, matrix_blocks
from proposal_builder.pipeline.figures import build_figures
from proposal_builder.pipeline.proposal_review import CheckedIssue, review_whole
from proposal_builder.pipeline.stages.draft import Drafter
from proposal_builder.pipeline.stages.fill_facts import fill_sections
from proposal_builder.scorecard.checks import ScopeNumber, ScoreInputs, run_code_checks
from proposal_builder.scorecard.document import doc_from_sections
from proposal_builder.scorecard.models import CheckedGrade, load_rules
from proposal_builder.scorecard.reviewer import review

# Rewrites asked for by the whole-proposal reviewer, most damaging issues first. Requirement
# gaps are always rewritten; this only caps the extra ones.
MAX_ISSUE_REWRITES = 8

GRADE_TEXT = {
    "met": "Addressed",
    "partly_met": "Partly addressed",
    "not_met": "Not yet addressed",
    "cannot_tell": "See referenced document",
    "not_graded": "Not checked",
}


def scope_numbers_from_map(smap: SolicitationMap) -> list[ScopeNumber]:
    """Scope facts → scorecard matching terms: the figure's digits plus the first letters of
    what it counts ("600" + "live" … "addr"), found together in one paragraph or table row."""
    out = []
    for i, f in enumerate(smap.scope_facts, 1):
        digits = re.findall(r"/\d+|\d[\d,]*", f.number)
        figure = digits[-1] if digits else f.number
        words = [w for w in re.findall(r"[a-zA-Z]{4,}", f.what) if w.lower() not in {"live", "total", "approximately", "about"}]
        noun = words[-1][:4].lower() if words else ""
        out.append(ScopeNumber(id=f"{i}: {f.number} {f.what}", match=[[figure, noun]] if noun else [[figure]]))
    return out


def client_names(smap: SolicitationMap) -> list[str]:
    return [n for n in [smap.client_name, *smap.client_short_names] if n]


class VerifyStage:
    name = "verify"
    title = "Checks + a separate reviewer → requirements checklist"
    output_model = VerifyResult

    def run(self, ctx: PipelineContext) -> VerifyResult:
        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        ingest = ctx.outputs["ingest"]
        plan: Plan = ctx.outputs["plan"]
        drafts: DraftResult = ctx.outputs["draft"]
        filled: FilledProposal = ctx.outputs["fill_facts"]
        rules = load_rules(ctx.settings.config_dir)
        tol = ctx.config.budgets.overrun_tolerance

        doc = doc_from_sections(filled.sections)
        grades = {g.requirement_id: g for g in review(ctx.llm, smap, doc, ctx.settings.prompts_dir, step="review")}

        issues, dropped = review_whole(ctx, smap, plan, doc, filled.figures)
        if dropped:
            trace_event(self.name, "proposal-issues-dropped", level="warn", count=len(dropped), items=dropped[:20])

        # One rewrite for sections whose requirements aren't fully answered, or that the
        # whole-proposal reviewer named — all of a section's feedback in one go.
        section_of = {rid: s for s in plan.sections if s.mode == "write" for rid in s.requirement_ids}
        weak: dict[str, list[CheckedGrade]] = {}
        for g in grades.values():
            if g.grade in ("not_met", "partly_met") and g.requirement_id in section_of:
                weak.setdefault(section_of[g.requirement_id].key, []).append(g)
        to_fix: dict[str, list[CheckedIssue]] = {}
        outcome: dict[int, str] = {}
        for n, i in enumerate(issues):
            if not i.key:
                outcome[n] = "to-do list"
            elif i.key in to_fix or i.key in weak or len(to_fix) < MAX_ISSUE_REWRITES:
                to_fix.setdefault(i.key, []).append(i)
                outcome[n] = "sent to the writer"
            else:
                outcome[n] = f"to-do list (more than {MAX_ISSUE_REWRITES} sections to rewrite)"
        keys = list(dict.fromkeys([*weak, *to_fix]))
        rewritten: list[str] = []
        if keys:
            drafter = Drafter(ctx)
            new_drafts = {d.key: d for d in drafts.sections}
            for key in keys:
                s = next(x for x in plan.sections if x.key == key)
                parts = []
                if key in weak:
                    parts.append(
                        "An independent reviewer found these requirements not fully answered:\n"
                        + "\n".join(
                            f"- {g.requirement_id} ({g.grade.replace('_', ' ')}): {g.requirement} — {g.reason}" for g in weak[key]
                        )
                    )
                if key in to_fix:
                    parts.append(
                        "A reviewer who read the whole proposal found these problems in this section:\n"
                        + "\n".join(
                            f"- {i.issue.problem} Fix: {i.issue.fix}" + (f' (Quote: "{i.issue.quote}")' if i.issue.quote else "")
                            for i in to_fix[key]
                        )
                    )
                feedback = "\n\n".join(parts) + "\nFix these; keep everything else."
                try:
                    new_drafts[key] = drafter.write(s, feedback=feedback)
                except Exception as exc:  # noqa: BLE001 — a failed rewrite keeps the draft that was there
                    trace_event(
                        "verify",
                        "rewrite-failed",
                        level="error",
                        section=f"{s.number} {s.heading}",
                        reason=describe_failure(exc),
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                    continue
                rewritten.append(f"{s.number} {s.heading}")
            drafts = drafts.model_copy(update={"sections": [new_drafts[d.key] for d in drafts.sections]})  # keeps the brief
            ctx.outputs["draft"] = drafts
            refilled, new_items, _ = fill_sections(ctx, plan, drafts, keys=set(keys))
            by_key = {s.key: s for s in refilled}
            wheres = {f"{s.number} {s.heading}" for s in refilled}
            figures, figure_notes = build_figures(ctx, plan, drafts)  # a rewritten schedule may change its timeline
            filled = FilledProposal(
                sections=[by_key.get(s.key, s) for s in filled.sections],
                open_items=[i for i in filled.open_items if i.where not in wheres] + new_items,
                placeholders_filled=filled.placeholders_filled,
                total_hours=filled.total_hours,
                figures=figures,
                figure_notes=figure_notes,
            )
            doc = doc_from_sections(filled.sections)
            if weak:
                again = review(
                    ctx.llm,
                    smap,
                    doc,
                    ctx.settings.prompts_dir,
                    step="review",
                    only_ids={g.requirement_id for gs in weak.values() for g in gs},
                )
                grades.update({g.requirement_id: g for g in again})
            trace_event(self.name, "rewrote-sections", sections=rewritten)

        matrix = build_matrix(smap, plan, grades, ingest=ingest, filled=filled.sections, internal_status=GRADE_TEXT)
        # Put the checklist into its section now, so the checks below (and the preview) see it.
        matrix_keys = {s.key for s in plan.sections if s.mode == "matrix"}
        table = matrix_blocks(matrix)
        filled = filled.model_copy(
            update={"sections": [s.model_copy(update={"blocks": table}) if s.key in matrix_keys else s for s in filled.sections]}
        )
        inputs = ScoreInputs(
            doc=doc_from_sections(filled.sections),
            rules=rules,
            budgets=ctx.config.budgets,
            facts=ctx.config.facts,
            smap=smap,
            ingest=ingest,
            client_names=client_names(smap),
            scope_numbers=scope_numbers_from_map(smap),
        )
        checks = run_code_checks(inputs)
        lengths = [
            {
                "section": f"{s.number} {s.heading}",
                "words": d.words,
                "budget": d.budget_words,
                "over": bool(d.budget_words and d.words > d.budget_words * (1 + tol)),
            }
            for s in plan.sections
            for d in drafts.sections
            if d.key == s.key
        ]

        items = list(filled.open_items)
        items += [
            OpenItem(needs=h.item, where=h.why, source="plan", owner_role=h.owner_role, due=h.due) for h in plan.human_inputs
        ]
        for g in grades.values():
            if g.grade in ("not_met", "partly_met", "cannot_tell", "not_graded"):
                s = section_of.get(g.requirement_id)
                items.append(
                    OpenItem(
                        needs=f"{GRADE_TEXT[g.grade]}: {g.requirement} — {g.reason}",
                        requirement_id=g.requirement_id,
                        where=f"{s.number} {s.heading}" if s else "",
                        source="reviewer",
                        owner_role="content",
                    )
                )
        items += [OpenItem(needs=note, source="check", owner_role="content") for note in filled.figure_notes]
        for f in filled.figures:
            if f.kind == "timeline":
                s = next((x for x in plan.sections if x.key == f.key), None)
                items.append(
                    OpenItem(
                        needs="Check the delivery timeline figure against the schedule (drawn from the writer's phases)",
                        where=f"{s.number} {s.heading}" if s else "",
                        source="check",
                        owner_role="content",
                    )
                )
        for n, i in enumerate(issues):
            if outcome[n].startswith("to-do"):
                items.append(
                    OpenItem(
                        needs=f"Whole-proposal review ({i.issue.kind.replace('_', ' ')}): {i.issue.problem} {i.issue.fix}",
                        where=i.where,
                        source="reviewer",
                        owner_role="content",
                    )
                )
        for c in checks:
            if c.status == "fail" and c.id not in ("hygiene.unfilled_placeholders",):
                items.append(
                    OpenItem(
                        needs=f"Check failed — {c.label}: {c.value} (target {c.target})"
                        + (f". {c.details[0]}" if c.details else ""),
                        source="check",
                        owner_role="content",
                    )
                )
        for x in lengths:
            if x["over"]:
                items.append(
                    OpenItem(
                        needs=f"Over its word budget: {x['words']} words vs {x['budget']}",
                        where=str(x["section"]),
                        source="check",
                        owner_role="content",
                    )
                )

        result = VerifyResult(
            checks=[c.model_dump() for c in checks],
            grades=[g.model_dump() for g in grades.values()],
            proposal_issues=[i.as_dict(outcome[n]) for n, i in enumerate(issues)],
            rewritten_sections=rewritten,
            section_lengths=lengths,
            matrix=matrix,
            open_items=items,
            proposal=filled,
        )
        n = len(grades)
        trace_stage(
            self.name,
            result,
            requirements_graded=n,
            met=sum(g.grade == "met" for g in grades.values()),
            not_met=sum(g.grade == "not_met" for g in grades.values()),
            rewritten=len(rewritten),
            proposal_issues=len(issues),
            proposal_issues_dropped=len(dropped),
            checks_failed=sum(c.status == "fail" for c in checks),
            open_items=len(items),
        )
        return result
