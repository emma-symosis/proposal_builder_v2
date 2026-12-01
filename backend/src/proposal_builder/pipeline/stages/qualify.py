"""Step 3 — should we apply? A Go / No-Go / Hold memo, before any writing.

For each entry requirement (pass/fail must-have from Step 2), code searches the library
for evidence and Claude judges met / not met / no proof. Code then checks the answer and
makes the recommendation itself, so it can't be talked into "Go":
- a verdict citing evidence that wasn't provided loses that citation; a "met" left with no
  valid evidence becomes "no proof";
- any "not met" → No-Go; otherwise any "no proof" → Hold; otherwise Go.
People make the decision (the bid gate after this step).
"""

from __future__ import annotations

from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.proposal import EntryCheck, HumanInput, QualifyAnswer, QualifyMemo
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext, working_days_before
from proposal_builder.pipeline.stages.ingest import parse_date

EVIDENCE_PER_REQUIREMENT = 5


def fact_evidence(ctx: PipelineContext) -> dict[str, str]:
    facts = ctx.config.facts
    out = {f"fact:{k}": f"{k.replace('_', ' ')}: {f.value}" for k, f in facts.company.items() if f.value is not None}
    for i, c in enumerate(facts.certifications, 1):
        out[f"fact:certification{i}"] = f"company certification: {c.name}" + (f" (expires {c.expires})" if c.expires else "")
    for i, p in enumerate(facts.insurance.policies, 1):
        out[f"fact:insurance{i}"] = f"insurance: {p.type}, {p.limit}" + (f", expires {p.expires}" if p.expires else "")
    return out


def card_evidence(ctx: PipelineContext, kind: str, cid: str) -> str:
    lib = ctx.library
    if kind == "person" and (p := lib.person(cid)):
        return (
            f"person: {p.name}, {p.title}; {p.years_experience if p.years_experience is not None else 'unstated'} years;"
            f" certifications {', '.join(p.certifications) or 'none'}; based in {p.location or 'unstated location'};"
            f" {p.employment or 'employment type unstated'}; {'available' if p.available else 'NOT available'}. {p.bio}"
        )
    if kind == "project" and (j := lib.project(cid)):
        when = (
            (j.period or "dates unstated")
            if j.start is None
            else f"{j.start:%b %Y}–{j.end:%b %Y}"
            if j.end
            else f"from {j.start:%b %Y}"
        )
        text = (
            f"past project: {j.client} ({j.industry}, {j.client_size}); {when};"
            f" delivered by {j.delivered_by or 'entity unconfirmed'}; {j.summary}"
        )
        if j.may_not_claim:
            # Without this, a utility project can look like proof of OT/SCADA experience it explicitly isn't.
            text += f" MUST NOT be claimed as: {'; '.join(j.may_not_claim)}."
        return text
    for m in lib.methods:
        if m.id == cid:
            return f"method note: {m.title}. {m.text}"
    return ""


def entry_deadline(smap: SolicitationMap) -> str | None:
    return parse_date(smap.rules.deadline) if smap.rules.deadline else None


class QualifyStage:
    name = "qualify"
    title = "Should we apply? Go / No-Go / Hold memo"
    output_model = QualifyMemo

    def run(self, ctx: PipelineContext) -> QualifyMemo:
        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        lib = ctx.library
        search = ctx.library_search()
        due = working_days_before(entry_deadline(smap))

        evidence = fact_evidence(ctx)
        entries = [(f"E{i}", e) for i, e in enumerate(smap.entry_requirements, 1)]
        if not entries:
            memo = QualifyMemo(
                recommendation="go",
                reasons=["The RFP states no pass/fail entry requirements."],
                checks=[],
                risks=[],
                human_inputs=[],
                library_source=lib.source,
                library_is_test_data=lib.is_test_data,
            )
            self._record(memo)
            return memo

        for _, e in entries:
            for hit in search.search(f"{e.quote} {e.summary}", kinds={"person", "project", "method"}, k=EVIDENCE_PER_REQUIREMENT):
                text = card_evidence(ctx, hit.kind, hit.id)
                if text:
                    evidence[hit.id] = text

        prompt = load_prompt(ctx.settings.prompts_dir, self.name)
        user = "\n".join(
            [
                "<rfp>",
                f"Client: {smap.client_name or 'not stated'}",
                f"Solicitation: {smap.solicitation_number} {smap.solicitation_title}".strip(),
                f"Deadline: {smap.rules.deadline or 'not stated'}",
                "</rfp>",
                "<entry_requirements>",
                *[f'{eid}: "{e.quote}" — {e.summary}' for eid, e in entries],
                "</entry_requirements>",
                "<evidence>",
                *[f"[{k}] {v}" for k, v in evidence.items()],
                "</evidence>",
            ]
        )
        answer = ctx.llm.call(
            self.name,
            QualifyAnswer,
            system=prompt.text,
            user=user,
            meta={"item": "entry-requirements", "prompt": prompt.provenance()},
        )

        by_id = {v.entry_id: v for v in answer.verdicts}
        checks: list[EntryCheck] = []
        for eid, e in entries:
            v = by_id.get(eid)
            if v is None:
                checks.append(
                    EntryCheck(
                        entry_id=eid,
                        requirement=e.summary,
                        quote=e.quote,
                        status="no_proof",
                        ai_status="(no verdict)",
                        evidence=[],
                        explanation="The reviewer gave no verdict, so it is treated as unproven.",
                    )
                )
                continue
            valid = [i for i in v.evidence_ids if i in evidence]
            dropped = [i for i in v.evidence_ids if i not in evidence]
            status = v.status
            note = v.explanation
            if dropped:
                trace_event(self.name, "evidence-not-provided", level="warn", entry=eid, ids=dropped)
            if status == "met" and not valid:
                status = "no_proof"
                note += " (Changed to 'no proof': the cited evidence wasn't in what was provided.)"
            checks.append(
                EntryCheck(
                    entry_id=eid,
                    requirement=e.summary,
                    quote=e.quote,
                    status=status,
                    ai_status=v.status,
                    evidence=[f"{i}: {evidence[i]}" for i in valid],
                    explanation=note,
                )
            )

        not_met = [c for c in checks if c.status == "not_met"]
        no_proof = [c for c in checks if c.status == "no_proof"]
        if not_met:
            rec, reasons = "no_go", [f"{c.entry_id} not met: {c.requirement}" for c in not_met]
        elif no_proof:
            rec, reasons = "hold", [f"{c.entry_id} has no proof in the library yet: {c.requirement}" for c in no_proof]
        else:
            rec, reasons = "go", ["Every entry requirement is supported by evidence in the library."]
        if lib.is_test_data:
            reasons.append(f"Built from {lib.test_label} — not a real bid decision.")

        inputs = [HumanInput(item=h.item, why=h.why, owner_role=h.owner_role, due=due) for h in answer.human_inputs]
        inputs.insert(
            0,
            HumanInput(
                item="Go / No-Go decision", why="Recommendation: " + rec.replace("_", "-"), owner_role="bid_decision", due=due
            ),
        )
        memo = QualifyMemo(
            recommendation=rec,
            reasons=reasons,
            checks=checks,
            risks=answer.risks,
            human_inputs=inputs,
            library_source=lib.source,
            library_is_test_data=lib.is_test_data,
            library_test_label=lib.test_label if lib.is_test_data else "",
        )
        self._record(memo)
        return memo

    def _record(self, memo: QualifyMemo) -> None:
        trace_stage(
            self.name,
            memo,
            recommendation=memo.recommendation,
            met=sum(c.status == "met" for c in memo.checks),
            not_met=sum(c.status == "not_met" for c in memo.checks),
            no_proof=sum(c.status == "no_proof" for c in memo.checks),
            human_inputs=len(memo.human_inputs),
        )
        if memo.library_is_test_data:
            trace_event(self.name, "test-library", level="warn", source=memo.library_source)
