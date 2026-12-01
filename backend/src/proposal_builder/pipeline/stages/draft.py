"""Step 5 — write each section separately.

One Claude call per section, several at a time. Each call gets the full outline (to know
where it fits) but **only its own** requirements, required contents, scope facts, picked
people and projects (as ids — facts stay as placeholders), method notes, one example from
a past winning proposal, and its word budget. The cover letter and executive summary are
written last, from short summaries of the finished sections.

Code checks every answer: a section more than `overrun_tolerance` over budget is sent
back once to be shortened; placeholders not on the allowed list are recorded (Step 6
turns them into errors). Nothing here types a fact.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from proposal_builder.llm import describe_failure
from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.proposal import (
    Block,
    DraftedSection,
    DraftResult,
    Plan,
    PlannedSection,
    ProposalBrief,
    SectionDraft,
)
from proposal_builder.models.rfp import IngestResult
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import current_run, trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext, parallel_map
from proposal_builder.pipeline.brief import make_brief
from proposal_builder.pipeline.clarifications import SHARE_ALL_BELOW_CHARS, Clarification, clarifications, total_chars
from proposal_builder.pipeline.placeholders import PLACEHOLDER, Resolver

WORKERS = 4
# Kinds whose writer sees every clarification, whatever the outline assigned.
ALL_CLARIFICATIONS = ("understanding", "pricing", "executive_summary")
# "How we'll do the work" sections: written to the four-part operational structure in the
# writer's instructions. Every other kind (cover letter, bios, forms…) keeps its own pattern.
OPERATIONAL = ("methodology_workstream", "governance", "schedule", "understanding")
_PRICE_HEADER = re.compile(r"\b(rate|price|cost|fee)\b", re.I)


def price_form_rows(ingest: IngestResult | None, smap: SolicitationMap, requirement_ids: list[str]) -> list[str]:
    """The client's own price form, as table rows: tables cited by the section's pricing
    requirements, and any table whose header asks for a rate, price, cost or fee. Lets the
    writer copy the categories, descriptions and hours instead of leaving them blank."""
    if ingest is None:
        return []
    nodes = {n.node_id: n for d in ingest.documents for n in d.nodes}
    cited = {nodes[r.source_piece].table_id for r in smap.requirements if r.id in requirement_ids and r.source_piece in nodes}
    tables: dict[str, list[str]] = {}
    for d in ingest.documents:
        for n in d.nodes:
            if n.kind != "table_row" or not n.table_id or not n.cells:
                continue
            tables.setdefault(n.table_id, []).append(" | ".join(c.strip() for c in n.cells))
    out: list[str] = []
    for tid, rows in tables.items():
        if tid in cited or (rows and _PRICE_HEADER.search(rows[0]) and re.search(r"hour", " ".join(rows), re.I)):
            out += [f"[table {tid}]", *rows]
    return out


def _short(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def block_words(b: Block) -> int:
    if b.kind in ("subheading", "paragraph"):
        return len(PLACEHOLDER.sub("x", b.text).split())
    if b.kind == "bullets":
        return sum(len(PLACEHOLDER.sub("x", i).split()) for i in b.items)
    return 0


def draft_words(d: SectionDraft) -> int:
    return sum(block_words(b) for b in d.blocks)


def draft_text(d: SectionDraft) -> str:
    out = []
    for b in d.blocks:
        if b.kind == "bullets":
            out += [f"- {i}" for i in b.items]
        elif b.kind == "table":
            out += [" | ".join(r) for r in b.rows]
        else:
            out.append(b.text)
    return "\n".join(out)


def placeholders_in(d: SectionDraft) -> set[str]:
    keys: set[str] = set()
    for b in d.blocks:
        for t in [b.text, *b.items, *[c for r in b.rows for c in r]]:
            keys.update(m.group(1) for m in PLACEHOLDER.finditer(t))
    return keys


class Drafter:
    """Writes (or rewrites) one planned section. Used by Step 5 and by Step 7's single rewrite."""

    def __init__(self, ctx: PipelineContext, brief: ProposalBrief | None = None) -> None:
        self.ctx = ctx
        self.smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        self.plan: Plan = ctx.outputs["plan"]
        self.prompt = load_prompt(ctx.settings.prompts_dir, "draft_section")
        self.resolver = Resolver(ctx.config.facts, ctx.library, self.plan)
        self.tolerance = ctx.config.budgets.overrun_tolerance
        self.ingest: IngestResult | None = ctx.outputs.get("ingest")
        self.qa = clarifications(self.ingest)
        self.share_all_qa = total_chars(self.qa) <= SHARE_ALL_BELOW_CHARS
        # Step 7's rewrites reuse the brief Step 5 made.
        saved = ctx.outputs.get("draft")
        self.brief = brief if brief is not None else getattr(saved, "brief", None)
        # Reading order of the body sections, for each writer's neighbours. The cover letter and
        # executive summary stand apart: they summarise the rest.
        self.order = [
            x for x in self.plan.sections if x.mode == "write" and x.section_kind not in ("cover_letter", "executive_summary")
        ]

    def _neighbours(self, s: PlannedSection) -> list[str]:
        keys = [x.key for x in self.order]
        if s.key not in keys:
            return []
        i = keys.index(s.key)
        out = []
        if i > 0:
            p = self.order[i - 1]
            out.append(f"Comes after: {p.number} {p.heading}" + (f" — {p.purpose}" if p.purpose else ""))
        if i + 1 < len(self.order):
            n = self.order[i + 1]
            out.append(f"Followed by: {n.number} {n.heading}" + (f" — {n.purpose}" if n.purpose else ""))
        return out

    def _brief_lines(self, s: PlannedSection) -> list[str]:
        b = self.brief
        if b is None:
            return []
        lines = [
            '<proposal_brief note="shared by every section\'s writer: keep to its storyline and use its terms exactly">',
            f"Storyline: {b.storyline}",
            f"How the sections follow on: {b.flow}",
        ]
        if b.glossary:
            lines += [
                "Terms to use exactly (never another name for the same thing):",
                *[f"- {g.term} — {g.meaning}" for g in b.glossary],
            ]
        if b.topic_homes:
            lines += [
                "Where each shared topic is explained in full (explain it only if it is yours; otherwise refer to it there):",
                *[f"- {t.topic} → section {t.section}{' (YOURS)' if t.section == s.number else ''}" for t in b.topic_homes],
            ]
        lines.append("</proposal_brief>")
        return lines

    def _context(self, s: PlannedSection) -> str:
        smap, lib = self.smap, self.ctx.library
        reqs = {r.id: r for r in self.smap.requirements}
        outline = [
            f"{'  ' * (x.level - 1)}{x.number} {x.heading}"
            + (f" — {_short(x.purpose)}" if x.purpose and x.key != s.key else "")
            + ("   ← YOUR SECTION" if x.key == s.key else "")
            for x in self.plan.sections
        ]
        lines = [
            "<proposal_context>",
            f"Client: {smap.client_name}"
            + (f" (also called {', '.join(smap.client_short_names)})" if smap.client_short_names else ""),
            f"Solicitation: {smap.solicitation_number} {smap.solicitation_title}".strip(),
            f"Proposal type: {smap.proposal_type}",
            "Outline:",
            *outline,
            "</proposal_context>",
            *self._brief_lines(s),
            "<your_section>",
            f"Number and heading: {s.number} {s.heading}",
            f"Kind: {s.section_kind}",
            *([f"Purpose: {s.purpose}"] if s.purpose else []),
            *(["Structure: operational (the four parts in your instructions)"] if s.section_kind in OPERATIONAL else []),
            *self._neighbours(s),
            f"Word budget: about {s.budget_words} words of paragraphs, bullets and subheadings (tables extra); "
            f"use most of it when you have the material, never more than {s.budget_words}",
            "Requirements to answer:",
            *[
                f'- {i} ({reqs[i].rfp_ref or "no ref"}): "{reqs[i].quote}" — {reqs[i].summary}'
                for i in s.requirement_ids
                if i in reqs
            ],
        ]
        if s.required_content:
            lines += ["Must contain:", *[f"- {c}" for c in s.required_content]]
        lines.append("</your_section>")
        criteria = smap.criteria_by_id()
        scored = [criteria[c] for c in s.criteria_ids if c in criteria]
        if scored:
            lines += [
                '<scored_on note="the scoring criteria this section earns points on: answer what they reward">',
                *[
                    f"- {e.name}"
                    + (f" — {e.points:g} points" if e.points else "")
                    + (f" ({e.weight_text})" if e.weight_text else "")
                    for e in scored
                ],
                "</scored_on>",
            ]
        changes = smap.changes_by_id()
        changed = [changes[c] for c in s.change_ids if c in changes]
        if changed:
            lines += [
                '<later_changes note="addenda and answers that override the original RFP: write the new version">',
                *[f"- {c.topic}: {c.summary}" + ("" if c.resolved else " (still unresolved)") for c in changed],
                "</later_changes>",
            ]
        if s.must_not_claim:
            lines += [
                '<must_not_claim note="never state or imply any of these, in any wording">',
                *[f"- {c}" for c in s.must_not_claim],
                "</must_not_claim>",
            ]
        qa = self._clarifications_for(s)
        if qa:
            lines += [
                '<clarifications note="the client\'s published answers; they override the RFP where they differ">',
                *[c.line() for c in qa],
                "</clarifications>",
            ]
        if s.section_kind == "pricing" or any(reqs[i].kind == "pricing" for i in s.requirement_ids if i in reqs):
            rows = price_form_rows(self.ingest, smap, s.requirement_ids)
            if rows:
                note = '<client_price_form note="copy its categories, descriptions and hours exactly">'
                lines += [note, *rows, "</client_price_form>"]
        if s.scope_fact_ids:
            home = next((x for x in self.plan.sections if x.section_kind == "understanding" and x.mode == "write"), None)
            if s.section_kind == "understanding" or home is None:
                note = "the client's scope: set it out here, in full"
            else:
                note = (
                    f"section {home.number} sets these out in full; cite a figure only where it sizes the work in "
                    "your section, once, and never recap the environment"
                )
            lines += [
                f'<scope_facts note="{note}">',
                *[f'- {f.number} — {f.what} ("{f.quote}")' for i, f in enumerate(smap.scope_facts) if i in s.scope_fact_ids],
                "</scope_facts>",
            ]
        staff = [a for a in self.plan.staff if a.person_id in s.person_ids] if s.person_ids else []
        if staff:
            lines.append("<team>")
            for a in staff:
                p = lib.person(a.person_id)
                if p:
                    lines.append(f"- {p.id}: {p.title}; covers {', '.join(p.work_types)}; {p.bio}")
            lines.append("</team>")
        if s.project_ids:
            lines.append("<past_projects>")
            for jid in s.project_ids:
                j = lib.project(jid)
                if j:
                    lines.append(
                        f"- {j.id}: {j.industry}; work: {', '.join(j.work_types)}; {j.summary} "
                        f"Outcome: {j.outcome or 'not stated'}"
                        + (f" Must NOT claim: {'; '.join(j.may_not_claim)}." if j.may_not_claim else "")
                    )
            lines.append("</past_projects>")
        methods = [m for m in lib.methods if m.id in s.method_ids]
        if methods:
            lines.append("<method_notes>")
            for m in methods:
                lines.append(
                    f"## {m.title}\n{m.text}\nSteps: {'; '.join(m.steps)}\nStandards: {', '.join(m.standards)}\n"
                    f"Deliverables: {', '.join(m.deliverables)}"
                )
            lines.append("</method_notes>")
        standards = [x for x in lib.standard_sections if x.id in s.standard_ids]
        if standards:
            lines.append('<standard_sections note="approved wording: adapt it to this client and keep its commitments">')
            lines += [f"## {x.title}\n{x.text}" for x in standards]
            lines.append("</standard_sections>")
        example = next((e for e in lib.examples if e.id == s.example_id and e.source_proposal not in self.ctx.held_out), None)
        if example:
            note = (
                "mirror its structure, mix of tables and prose, and precision — different client, never copy its facts"
                if s.section_kind in OPERATIONAL
                else "style only — different client, do not copy facts"
            )
            lines += [
                f'<example note="{note}">',
                f"{example.heading}\n{example.text}",
                "</example>",
            ]
        allowed = self.resolver.allowed_for(s)
        lines += ["<allowed_placeholders>", *[f"{{{{{k}}}}} — {v}" for k, v in allowed.items()], "</allowed_placeholders>"]
        return "\n".join(lines)

    def _clarifications_for(self, s: PlannedSection) -> list[Clarification]:
        if self.share_all_qa or s.section_kind in ALL_CLARIFICATIONS:
            return self.qa
        wanted = set(s.qa_ids)
        return [c for c in self.qa if c.id in wanted]

    def write(self, s: PlannedSection, *, others: str = "", feedback: str = "") -> DraftedSection:
        base = self._context(s)
        if others:
            base += f'\n<other_sections note="already written — summarise and stay consistent">\n{others}\n</other_sections>'
        user = base + (f"\n<feedback>\n{feedback}\n</feedback>" if feedback else "")
        attempt = "rewrite" if feedback else "draft"
        draft = self.ctx.llm.call(
            "draft_section",
            SectionDraft,
            system=self.prompt.text,
            user=user,
            meta={"item": f"{s.key}-{attempt}", "prompt": self.prompt.provenance(), "section": s.heading},
        )
        attempts = 1
        words = draft_words(draft)
        limit = int(s.budget_words * (1 + self.tolerance))
        if s.budget_words and words > limit:
            trace_event("draft", "over-budget-shortening", level="warn", section=s.heading, words=words, budget=s.budget_words)
            shorten = (
                f"Your draft below has {words} words; the budget is {s.budget_words}. Rewrite it in at most "
                f"{s.budget_words} words. Keep every requirement answered and every placeholder; cut repetition and "
                f"general statements first.\n<previous_draft>\n{json.dumps(draft.model_dump())}\n</previous_draft>"
            )
            draft = self.ctx.llm.call(
                "draft_section",
                SectionDraft,
                system=self.prompt.text,
                user=base + f"\n<feedback>\n{shorten}\n</feedback>",
                meta={"item": f"{s.key}-shorten", "prompt": self.prompt.provenance(), "section": s.heading},
            )
            attempts, words = 2, draft_words(draft)
            if words > limit:
                trace_event("draft", "still-over-budget", level="warn", section=s.heading, words=words, budget=s.budget_words)
        allowed = set(self.resolver.allowed_for(s))
        unknown = sorted(k for k in placeholders_in(draft) if k not in allowed)
        if unknown:
            trace_event("draft", "placeholders-not-allowed", level="warn", section=s.heading, keys=unknown)
        return DraftedSection(
            key=s.key, draft=draft, words=words, budget_words=s.budget_words, attempts=attempts, unknown_placeholders=unknown
        )


def summary_of(s: PlannedSection, d: DraftedSection) -> str:
    first = next((b.text for b in d.draft.blocks if b.kind == "paragraph"), "")
    first = " ".join(first.split()[:60])
    commits = "; ".join(d.draft.commitments[:6])
    return f"{s.number} {s.heading}: {first}" + (f" Commitments: {commits}" if commits else "")


class SectionsFailed(RuntimeError):
    """Some sections couldn't be written even after retries. The others are saved, so resuming
    the run writes only the missing ones."""

    plain_message = True

    def __init__(self, failed: list[tuple[str, str]], total: int) -> None:
        self.failed = failed
        listed = "; ".join(f"{where} ({why})" for where, why in failed)
        super().__init__(
            f"{len(failed)} of {total} sections couldn't be written: {listed} "
            f"The other {total - len(failed)} are saved — resume the run to write only the missing ones."
        )


class Checkpoint:
    """Each section written in Step 5 is saved the moment it's finished, in the run's folder
    (`partial/draft/`), with the shared brief. A resumed Step 5 picks them up instead of paying
    for them again — but only if the plan and the writer's instructions are unchanged."""

    def __init__(self, plan: Plan, prompt: dict[str, object]) -> None:
        run = current_run()
        self.dir: Path | None = run.dir / "partial" / "draft" if run else None
        self.fingerprint = hashlib.sha256((plan.model_dump_json() + json.dumps(prompt, sort_keys=True)).encode()).hexdigest()

    def load(self) -> tuple[dict[str, DraftedSection], dict[str, Any] | None]:
        if self.dir is None or not (self.dir / "meta.json").exists():
            return {}, None
        if json.loads((self.dir / "meta.json").read_text(encoding="utf-8")).get("fingerprint") != self.fingerprint:
            shutil.rmtree(self.dir, ignore_errors=True)  # written from a different plan or prompt: stale
            return {}, None
        sections = {f.stem: DraftedSection.model_validate_json(f.read_text(encoding="utf-8")) for f in self.dir.glob("S*.json")}
        brief = self.dir / "brief.json"
        return sections, json.loads(brief.read_text(encoding="utf-8")) if brief.exists() else None

    def _write(self, name: str, text: str) -> None:
        if self.dir is None:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        if not (self.dir / "meta.json").exists():
            (self.dir / "meta.json").write_text(json.dumps({"fingerprint": self.fingerprint}), encoding="utf-8")
        tmp = self.dir / f".{name}.tmp"
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self.dir / name)  # whole file or nothing, even if the run is stopped mid-write

    def save(self, d: DraftedSection) -> None:
        self._write(f"{d.key}.json", d.model_dump_json())

    def save_brief(self, brief: ProposalBrief | None, notes: list[str]) -> None:
        self._write("brief.json", json.dumps({"brief": brief.model_dump() if brief else None, "notes": notes}))

    def clear(self) -> None:
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)


class DraftStage:
    name = "draft"
    title = "Write each section with {{placeholders}} for facts"
    output_model = DraftResult

    def run(self, ctx: PipelineContext) -> DraftResult:
        plan: Plan = ctx.outputs["plan"]
        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        writable = [s for s in plan.sections if s.mode == "write"]
        first = [s for s in writable if not s.write_last]
        last = [s for s in writable if s.write_last]
        checkpoint = Checkpoint(plan, load_prompt(ctx.settings.prompts_dir, "draft_section").provenance())
        done, saved_brief = checkpoint.load()
        done = {k: v for k, v in done.items() if k in {s.key for s in writable}}
        if saved_brief is not None:
            brief = ProposalBrief.model_validate(saved_brief["brief"]) if saved_brief["brief"] else None
            brief_notes = list(saved_brief["notes"])
        else:
            brief, brief_notes = make_brief(ctx, smap, plan)
            checkpoint.save_brief(brief, brief_notes)
        if done:
            trace_event("draft", "reusing-saved-sections", sections=len(done), of=len(writable))
        drafter = Drafter(ctx, brief=brief)

        def attempt(s: PlannedSection, others: str = "") -> DraftedSection | Exception:
            """Writes one section and saves it; a failure is returned, not raised, so the others carry on."""
            if s.key in done:
                return done[s.key]
            try:
                d = drafter.write(s, others=others)
            except Exception as exc:  # noqa: BLE001 — listed in SectionsFailed below, and in the trace
                trace_event(
                    "draft",
                    "section-failed",
                    level="error",
                    section=f"{s.number} {s.heading}",
                    reason=describe_failure(exc),
                    detail=f"{type(exc).__name__}: {exc}",
                )
                return exc
            checkpoint.save(d)
            return d

        def finished(sections: list[PlannedSection], results: list[DraftedSection | Exception]) -> None:
            failed = []
            for s, r in zip(sections, results, strict=True):
                if isinstance(r, Exception):
                    failed.append((f"{s.number} {s.heading}", describe_failure(r)))
                else:
                    done[s.key] = r
            if failed:
                raise SectionsFailed(failed, len(writable))

        finished(first, parallel_map(attempt, first, workers=WORKERS))
        others = "\n".join(summary_of(s, done[s.key]) for s in first)
        finished(last, [attempt(s, others) for s in last])

        result = DraftResult(sections=[done[s.key] for s in writable], brief=brief, brief_notes=brief_notes)
        trace_stage(
            self.name,
            result,
            sections=len(result.sections),
            words=sum(d.words for d in result.sections),
            budget=sum(d.budget_words for d in result.sections),
            over_budget=sum(1 for d in result.sections if d.budget_words and d.words > d.budget_words * (1 + drafter.tolerance)),
            gaps=sum(len(d.draft.gaps) for d in result.sections),
            brief=brief is not None,
            brief_topics=len(brief.topic_homes) if brief else 0,
        )
        checkpoint.clear()  # the step's output is saved in full now
        return result
