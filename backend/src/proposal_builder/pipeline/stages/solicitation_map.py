"""Step 2 — read the whole RFP once and produce the solicitation map.

One Claude call receives every piece from Step 1 (with ids, RFP numbering, pages and
"newest wins" file order) and returns a `SolicitationMap`: requirements, the response
outline, submission rules, scoring, entry requirements, later-document changes and open
questions. Then code checks the answer before anything downstream uses it:

- every cited piece exists, and every quote really appears in the piece it cites;
- RFP references ("V.B", "4.2.b") exist in the RFP;
- outline sections only point at real requirements, and every written-answer
  requirement belongs to exactly one section;
- no later document mentions a deadline-like date that the map ignored;
- numbered RFP items no requirement cites are listed (for a person to glance at).

Problems are recorded in the trace as warnings — the map is kept either way, because a
person reviews it before it is used.

**A second reader, then one rewrite.** A reviewer (a different model, `prompts/map_review.md`)
reads the RFP again, first writing down the work the client is buying without looking at the
map, then listing what the map missed or got wrong. If it found anything, the first reader
fills in the map once more with that feedback. All three are kept — the first map, the
review and the rewritten map — with a summary of what changed, so the review's benefit can
be measured. New Mexico, Nov 2026: the first map held only the submission instructions and
none of the six deliverables.

A person then approves the requirements, deadline and scoring (the `requirements` gate)
before anything else runs.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.rfp import IngestResult, RfpDocument, RfpNode
from proposal_builder.models.solicitation import MapCore, MapReview, RfpProfile, SolicitationMap, combine_map, split_map
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.readers.common import normalize_for_match
from proposal_builder.pipeline.stages.ingest import parse_date

# ~150k tokens. Above this the single-call design doesn't fit; a split-and-merge fallback
# is not built yet, so the step stops with a clear message instead of cutting text off.
MAX_INPUT_CHARS = 600_000

_DEADLINE_WORDS = re.compile(
    r"\b(due|deadline|no later than|closing date|submission date|submittal date|extended|extension)\b", re.I
)


TASK_MAP = (
    "Pass 1 of 2: fill in the map form: requirements, the outline, rules, scoring, entry requirements, later changes "
    "and open questions. The client details, scope figures and each section's required contents are collected in pass 2."
)
TASK_REWRITE = (
    "Pass 1 again: a reviewer has checked your map against the RFP. Fill in the complete map form once more, "
    "applying every fix below that the RFP supports (check each against the cited pieces; ignore one the RFP "
    "doesn't support). Keep everything that was right. Requirement ids may be renumbered.\n"
    "<your_previous_map>\n{previous}\n</your_previous_map>\n<review>\n{review}\n</review>"
)
TASK_PROFILE_REWRITE = (
    "Pass 2 again: a reviewer found these problems with the client details or scope figures. Fill in the complete "
    "profile form once more, applying each fix the RFP supports.\n<review>\n{review}\n</review>\nOutline:\n{outline}"
)
TASK_PROFILE = (
    "Pass 2 of 2: fill in the profile form: the client and the solicitation (rule 10), the client's scope figures "
    "(rule 11), and what each of these outline sections must contain (rule 12). Copy each heading exactly as listed.\n"
    "Outline:\n{outline}"
)


class InputTooLargeError(Exception):
    pass


# ── input ───────────────────────────────────────────────────────────────────────────────


def _piece_line(n: RfpNode) -> str:
    text = " ".join(n.text.split())
    tags = [n.node_id]
    if n.kind == "qa_item" and n.qa:
        tags.append(f"Q{n.qa.number}" + (f" asked {n.qa.date}" if n.qa.date else ""))
        return f"[{' | '.join(tags)}] Q: {' '.join(n.qa.question.split())} A: {' '.join(n.qa.answer.split())}"
    if n.ref:
        tags.append(f"ref {n.ref}")
    if n.kind == "table_row":
        tags.append(
            f"table {n.table_id.split('-')[-1] if n.table_id else '?'} row {n.row_index}" + (" header" if n.is_header_row else "")
        )
    if n.page:
        tags.append(f"p{n.page}")
    if n.source in ("textbox", "footnote"):
        tags.append(n.source)
    context = n.path[:-1] if (n.ref or n.kind == "heading") else n.path
    if context:
        tags.append("in " + " > ".join(context))
    return f"[{' | '.join(tags)}] {text}"


def render_input(ingest: IngestResult) -> str:
    docs = sorted(ingest.documents, key=lambda d: d.order)
    out: list[str] = []
    for i, d in enumerate(docs, start=1):
        meta = [f"role: {d.role}"]
        if d.addendum_number:
            meta.append(f"addendum no. {d.addendum_number}")
        if d.issued_date:
            meta.append(f"dated {d.issued_date}")
        if d.pages:
            meta.append(f"{d.pages}{'~' if d.pages_approximate else ''} pages")
        header = f"=== FILE {i} of {len(docs)}: {d.filename} ({', '.join(meta)}) ==="
        if d.status in ("unsupported", "failed"):
            out.append(f"{header}\n(NOT READ: {d.message})\n")
            continue
        lines = [_piece_line(n) for n in d.nodes]
        if d.status == "partial":
            lines.insert(0, f"(PARTLY READ: {d.message})")
        out.append(header + "\n" + "\n".join(lines) + "\n")
    return "\n".join(out)


# ── checks ──────────────────────────────────────────────────────────────────────────────

QuoteStatus = Literal["ok", "in_other_piece", "not_found", "unknown_piece", "words_left_out"]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuoteCheck(_M):
    item: str
    source_piece: str
    status: QuoteStatus
    found_in: str | None = None


class RefIssue(_M):
    item: str
    ref: str


class OutlineIdIssue(_M):
    section: str
    ids: list[str]


class UncitedItem(_M):
    piece: str
    filename: str
    ref: str
    text: str


class MapChecks(_M):
    quotes: list[QuoteCheck]
    unknown_pieces: list[str]
    unknown_rfp_refs: list[RefIssue]
    outline_unknown_requirement_ids: list[OutlineIdIssue]
    narrative_unassigned: list[str]
    in_several_sections: list[str]
    duplicate_requirement_ids: list[str]
    numbered_items_not_cited: list[UncitedItem]
    qa_items_total: int
    qa_items_cited: int
    deadline_warning: str | None
    # Scope facts whose figure doesn't appear in their own quote.
    scope_numbers_not_in_quote: list[str] = []

    @property
    def quotes_not_found(self) -> list[QuoteCheck]:
        return [q for q in self.quotes if q.status in ("not_found", "unknown_piece")]


_QA_LABEL = re.compile(r"(?:^|\s)[QA]:\s")


def _match_form(text: str) -> str:
    """Text as the quote check compares it: table cell bars and the Q:/A: labels shown to the AI
    don't count, so "External Penetration Test | $" matches the row "1 | | External Penetration Test | | $"."""
    return " ".join(normalize_for_match(_QA_LABEL.sub(" ", text.replace("|", " "))).split())


def _quote_parts(quote: str, *, fine: bool = False) -> list[str]:
    """The pieces of a quote that must appear, in order. "…" marks a gap. With `fine`, sentences
    and list items are separate pieces too, for a quote joining a lead-in to the list under it,
    or skipping a sentence without marking it."""
    pattern = r"\.\.\.|…|\[\.\.\.\]" + (r"|(?<=[.;:,])\s+" if fine else "")
    parts = [_match_form(p).strip(" .,;:") for p in re.split(pattern, quote)]
    return [p for p in parts if len(p) >= (5 if fine else 8)] or [_match_form(quote)]


def _contains(haystack: str, parts: list[str], max_span: int = 0) -> bool:
    """True when every part is in `haystack`, in order (and, with `max_span`, all within that many
    characters of the first, so words scattered across a long document don't count)."""
    start = 0
    while True:
        first = haystack.find(parts[0], start)
        if first < 0:
            return False
        pos, ok = first + len(parts[0]), True
        for part in parts[1:]:
            i = haystack.find(part, pos)
            if i < 0:
                return False
            pos = i + len(part)
        if not max_span or pos - first <= max_span:
            return ok
        start = first + 1


def _node_match_text(n: RfpNode) -> str:
    if n.qa:
        return _match_form(f"{n.qa.question} {n.qa.answer} {n.text}")
    return _match_form(n.text)


def _norm_ref(ref: str) -> str:
    ref = re.sub(r"^(section|sec\.|§|tab|part|article)\s*", "", ref.strip(), flags=re.I)
    return ref.strip(" .()").upper().replace(" ", "")


def known_refs(ingest: IngestResult) -> set[str]:
    refs: set[str] = set()
    for d in ingest.documents:
        for n in d.nodes:
            if n.ref:
                refs.add(_norm_ref(n.ref))
            if n.qa and n.qa.number:
                refs.add(f"Q{n.qa.number}".upper())
            labels = [p for p in n.path if len(p) <= 12]  # refs, not unnumbered heading text
            for start in range(len(labels)):
                refs.add(_norm_ref(".".join(labels[start:])))
                refs.add(_norm_ref(".".join(labels[: start + 1])))
    return refs


def check_map(smap: SolicitationMap, ingest: IngestResult) -> MapChecks:
    nodes = {n.node_id: (d, n) for d in ingest.documents for n in d.nodes}
    texts = {nid: _node_match_text(n) for nid, (_, n) in nodes.items()}
    doc_text = {d.doc_id: " ".join(texts[n.node_id] for n in d.nodes) for d in ingest.documents}
    refs = known_refs(ingest)

    quotes: list[QuoteCheck] = []
    unknown_pieces: list[str] = []
    cited: set[str] = set()

    def check_quote(item: str, piece: str, quote: str) -> None:
        cited.add(piece)
        if piece not in nodes:
            unknown_pieces.append(f"{item} → {piece}")
            quotes.append(QuoteCheck(item=item, source_piece=piece, status="unknown_piece"))
            return
        parts = _quote_parts(quote)
        if _contains(texts[piece], parts):
            quotes.append(QuoteCheck(item=item, source_piece=piece, status="ok"))
            return
        other = next((nid for nid, t in texts.items() if _contains(t, parts)), None)
        if other is None:
            # A quote running across neighbouring pieces (a lead-in and the list under it), or
            # skipping a sentence without "…", still counts as found when every sentence or list
            # item is there, in order, close together.
            fine = _quote_parts(quote, fine=True)
            span = int(len(quote) * 1.5) + 300
            other = next(
                (
                    f"{d.filename} (spans pieces)"
                    for d in ingest.documents
                    if _contains(doc_text[d.doc_id], parts, span) or _contains(doc_text[d.doc_id], fine, span)
                ),
                None,
            )
        status: QuoteStatus = "in_other_piece" if other else "not_found"
        if other is None:
            # Every word is there, in order and close together, but some words in between were
            # left out. Not treated as found: a dropped "not" changes the meaning. A person checks.
            words = [w for w in _match_form(quote).split() if len(w) >= 3]
            span = int(len(quote) * 1.3) + 60
            loose = next((d.filename for d in ingest.documents if words and _contains(doc_text[d.doc_id], words, span)), None)
            if loose:
                status, other = "words_left_out", loose
        quotes.append(QuoteCheck(item=item, source_piece=piece, status=status, found_in=other))

    for r in smap.requirements:
        check_quote(r.id, r.source_piece, r.quote)
    for i, e in enumerate(smap.entry_requirements, start=1):
        check_quote(f"Entry{i}", e.source_piece, e.quote)
    scope_bad: list[str] = []
    for i, f in enumerate(smap.scope_facts, start=1):
        check_quote(f"Scope{i}", f.source_piece, f.quote)
        if normalize_for_match(f.number) not in normalize_for_match(f.quote):
            scope_bad.append(f"Scope{i}: '{f.number}' not in its quote")
    for s in smap.outline:
        if s.source_piece:
            cited.add(s.source_piece)
            if s.source_piece not in nodes:
                unknown_pieces.append(f"outline '{s.heading}' → {s.source_piece}")
    for c in smap.later_changes:
        cited.update(p for p in (c.earlier_piece, c.later_piece) if p)

    ref_items = [(r.id, r.rfp_ref) for r in smap.requirements] + [(f"outline '{s.heading}'", s.rfp_ref) for s in smap.outline]
    unknown_rfp_refs = [RefIssue(item=item, ref=ref) for item, ref in ref_items if ref and _norm_ref(ref) not in refs]

    req_ids = [r.id for r in smap.requirements]
    known_ids = set(req_ids)
    dupes = sorted({i for i in req_ids if req_ids.count(i) > 1})
    sections_per_req: dict[str, int] = {}
    outline_unknown: list[OutlineIdIssue] = []
    for s in smap.outline:
        bad = [i for i in s.requirement_ids if i not in known_ids]
        if bad:
            outline_unknown.append(OutlineIdIssue(section=s.heading, ids=bad))
        for i in set(s.requirement_ids):
            sections_per_req[i] = sections_per_req.get(i, 0) + 1
    # With no required structure there is nothing to assign to yet: the outline step does it.
    unassigned = (
        [r.id for r in smap.requirements if r.kind == "narrative" and r.id not in sections_per_req] if smap.outline else []
    )
    several = sorted(i for i, c in sections_per_req.items() if c > 1)

    uncited = [
        UncitedItem(piece=n.node_id, filename=d.filename, ref=n.ref or "", text=" ".join(n.text.split())[:140])
        for d in ingest.documents
        for n in d.nodes
        if n.ref and n.kind in ("list_item", "table_row", "paragraph") and n.node_id not in cited
    ]
    qa_nodes = [n for d in ingest.documents for n in d.nodes if n.kind == "qa_item"]

    return MapChecks(
        quotes=quotes,
        unknown_pieces=unknown_pieces,
        unknown_rfp_refs=unknown_rfp_refs,
        outline_unknown_requirement_ids=outline_unknown,
        narrative_unassigned=unassigned,
        in_several_sections=several,
        duplicate_requirement_ids=dupes,
        numbered_items_not_cited=uncited,
        qa_items_total=len(qa_nodes),
        qa_items_cited=sum(1 for n in qa_nodes if n.node_id in cited),
        deadline_warning=_deadline_check(smap, ingest, nodes),
        scope_numbers_not_in_quote=scope_bad,
    )


def _deadline_check(smap: SolicitationMap, ingest: IngestResult, nodes: dict[str, tuple[RfpDocument, RfpNode]]) -> str | None:
    """Flags a deadline-like date in a file newer than the one the map took its deadline from."""
    src = smap.rules.deadline_source_piece
    if not smap.rules.deadline:
        return "No proposal deadline was identified — check the RFP."
    if not src or src not in nodes:
        return None
    src_order = nodes[src][0].order
    for d in sorted(ingest.documents, key=lambda d: d.order, reverse=True):
        if d.order <= src_order:
            break
        for n in d.nodes:
            text = f"{n.qa.question} {n.qa.answer}" if n.qa else n.text
            if _DEADLINE_WORDS.search(text) and parse_date(text):
                return (
                    f"{d.filename} ({n.node_id}) is newer than the deadline's source and mentions "
                    f"'{_DEADLINE_WORDS.search(text).group(0)}' with a date ({parse_date(text)}) — "  # type: ignore[union-attr]
                    "check the deadline wasn't changed."
                )
    return None


# ── stage ───────────────────────────────────────────────────────────────────────────────


class SolicitationMapResult(_M):
    map: SolicitationMap  # the map later steps use (the rewrite, when there was one)
    checks: MapChecks
    prompt: dict[str, object]
    input_chars: int
    # The review, kept so its benefit can be measured: what the first reader produced, what the
    # reviewer said, and what changed in the rewrite.
    first_map: SolicitationMap | None = None  # set only when the map was rewritten
    first_checks: MapChecks | None = None
    review: MapReview | None = None
    rewritten: bool = False
    review_changes: dict[str, object] = {}
    review_prompt: dict[str, object] = {}


def render_map_for_review(smap: SolicitationMap) -> str:
    """The map in short, for the reviewer."""
    r = smap.rules
    lines = [
        f"Client: {smap.client_name} | Solicitation: {smap.solicitation_number} {smap.solicitation_title}",
        f"Proposal type: {smap.proposal_type}",
        f"Deadline: {r.deadline or '(none)'} (from {r.deadline_source_piece or '—'}) | Questions deadline: "
        f"{r.questions_deadline or '(none)'} | Page limit: {r.page_limit_pages or 'none'} | Delivery: {r.delivery_method}",
        "<requirements>",
        *[
            f"- {q.id} | {q.source_piece} | ref {q.rfp_ref or '—'} | {q.kind}{'' if q.mandatory else ' (optional)'} | "
            f'{q.summary} | "{q.quote[:160]}"'
            for q in smap.requirements
        ],
        "</requirements>",
        f'<outline prescribed="{str(smap.response_outline_prescribed).lower()}">',
        *[
            f"- {o.rfp_ref or '—'} | {o.heading} | kind {o.section_kind}"
            + (f" | under {o.parent_rfp_ref}" if o.parent_rfp_ref else "")
            + (f" | answers {', '.join(o.requirement_ids)}" if o.requirement_ids else "")
            for o in smap.outline
        ],
        "</outline>",
        "<scoring>",
        *[f"- {e.name} | {e.points or '—'} | {e.weight_text}" for e in smap.evaluation],
        "</scoring>",
        "<entry_requirements>",
        *[f"- {e.rfp_ref or '—'} | {e.summary}" for e in smap.entry_requirements],
        "</entry_requirements>",
        "<scope_facts>",
        *[f"- {f.number} | {f.what}" for f in smap.scope_facts],
        "</scope_facts>",
    ]
    return "\n".join(lines)


def render_review(review: MapReview) -> str:
    return "\n".join(
        f"- [{i.kind}] {i.requirement_id + ': ' if i.requirement_id else ''}{i.problem} Fix: {i.fix}"
        + (f' (piece {i.source_piece}: "{i.quote}")' if i.source_piece else "")
        for i in review.issues
    )


def compare_maps(a: SolicitationMap, b: SolicitationMap, ca: MapChecks, cb: MapChecks) -> dict[str, object]:
    """What the rewrite changed, matched by each requirement's quote (ids may be renumbered)."""

    def key(q: str) -> str:
        return normalize_for_match(q)[:120]

    ka = {key(r.quote): r for r in a.requirements}
    kb = {key(r.quote): r for r in b.requirements}

    def kinds(m: SolicitationMap) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in m.requirements:
            out[r.kind] = out.get(r.kind, 0) + 1
        return out

    return {
        "requirements": [len(a.requirements), len(b.requirements)],
        "by_kind": [kinds(a), kinds(b)],
        "added": [f"{r.rfp_ref + ' ' if r.rfp_ref else ''}{r.summary} ({r.kind})" for k, r in kb.items() if k not in ka],
        "removed": [f"{r.rfp_ref + ' ' if r.rfp_ref else ''}{r.summary} ({r.kind})" for k, r in ka.items() if k not in kb],
        "relabelled": [f"{r.summary}: {ka[k].kind} → {r.kind}" for k, r in kb.items() if k in ka and ka[k].kind != r.kind],
        "deadline": [a.rules.deadline, b.rules.deadline],
        "scoring_criteria": [len(a.evaluation), len(b.evaluation)],
        "entry_requirements": [len(a.entry_requirements), len(b.entry_requirements)],
        "scope_facts": [len(a.scope_facts), len(b.scope_facts)],
        "quotes_not_found": [len(ca.quotes_not_found), len(cb.quotes_not_found)],
    }


class SolicitationMapStage:
    output_model = SolicitationMapResult
    name = "solicitation_map"
    title = "Read the whole RFP once → requirements, outline, rules, scoring"

    def run(self, ctx: PipelineContext) -> SolicitationMapResult:
        ingest: IngestResult = ctx.outputs["ingest"]
        if not any(d.status in ("complete", "partial") for d in ingest.documents):
            trace_event(self.name, "nothing-to-read", level="error")
            raise ValueError("No RFP file could be read in Step 1 — nothing to map.")

        rfp_text = render_input(ingest)
        if len(rfp_text) > MAX_INPUT_CHARS:
            trace_event(self.name, "input-too-large", level="error", chars=len(rfp_text), limit=MAX_INPUT_CHARS)
            raise InputTooLargeError(
                f"The RFP is {len(rfp_text):,} characters; the single-read limit is {MAX_INPUT_CHARS:,}. "
                "Remove files that aren't part of the solicitation, or build the split-and-merge fallback."
            )

        prompt = load_prompt(ctx.settings.prompts_dir, self.name)
        # Two passes over the same RFP (see models/solicitation.py for why). The RFP block is
        # marked for caching, so the second pass reads it at about a tenth of the price.
        rfp_block = {"type": "text", "text": f"<rfp_package>\n{rfp_text}\n</rfp_package>", "cache_control": {"type": "ephemeral"}}
        core = ctx.llm.call(
            self.name,
            MapCore,
            system=prompt.text,
            user=[rfp_block, {"type": "text", "text": TASK_MAP}],
            meta={"item": "rfp", "prompt": prompt.provenance(), "input_chars": len(rfp_text)},
        )
        outline = "\n".join(f"- {o.heading}" + (f" ({o.rfp_ref})" if o.rfp_ref else "") for o in core.outline)
        profile = ctx.llm.call(
            self.name,
            RfpProfile,
            system=prompt.text,
            user=[rfp_block, {"type": "text", "text": TASK_PROFILE.format(outline=outline or "(no sections)")}],
            meta={"item": "profile", "prompt": prompt.provenance()},
        )
        smap = combine_map(core, profile)
        checks = check_map(smap, ingest)
        result = SolicitationMapResult(map=smap, checks=checks, prompt=prompt.provenance(), input_chars=len(rfp_text))

        # A second reader checks the map; if it finds anything, the first reader rewrites it once.
        review_prompt = load_prompt(ctx.settings.prompts_dir, "map_review")
        review = ctx.llm.call(
            "map_review",
            MapReview,
            system=review_prompt.text,
            user=[
                {"type": "text", "text": f"<rfp_package>\n{rfp_text}\n</rfp_package>"},
                {"type": "text", "text": f"<map>\n{render_map_for_review(smap)}\n</map>"},
            ],
            meta={"item": "map review", "prompt": review_prompt.provenance()},
        )
        result.review, result.review_prompt = review, review_prompt.provenance()
        trace_event(self.name, "map-reviewed", issues=len(review.issues), verdict=review.verdict)
        if review.issues:
            feedback = render_review(review)
            first_core, first_profile = split_map(smap)
            core = ctx.llm.call(
                self.name,
                MapCore,
                system=prompt.text,
                user=[
                    rfp_block,
                    {
                        "type": "text",
                        "text": TASK_REWRITE.format(previous=first_core.model_dump_json(), review=feedback),
                    },
                ],
                meta={"item": "rewrite", "prompt": prompt.provenance()},
            )
            profile = first_profile
            profile_issues = [i for i in review.issues if i.kind == "scope_fact"]
            if profile_issues:
                outline = "\n".join(f"- {o.heading}" + (f" ({o.rfp_ref})" if o.rfp_ref else "") for o in core.outline)
                profile = ctx.llm.call(
                    self.name,
                    RfpProfile,
                    system=prompt.text,
                    user=[
                        rfp_block,
                        {
                            "type": "text",
                            "text": TASK_PROFILE_REWRITE.format(
                                review=render_review(MapReview(work=[], issues=profile_issues, verdict="")),
                                outline=outline or "(no sections)",
                            ),
                        },
                    ],
                    meta={"item": "profile rewrite", "prompt": prompt.provenance()},
                )
            # Otherwise the first profile is kept: section contents are matched to the new outline by heading.
            new_map = combine_map(core, profile)
            new_checks = check_map(new_map, ingest)
            result.first_map, result.first_checks = smap, checks
            result.map, result.checks, result.rewritten = new_map, new_checks, True
            result.review_changes = compare_maps(smap, new_map, checks, new_checks)
            trace_event(self.name, "map-rewritten", changes=result.review_changes)
        self._record(result)
        return result

    def _record(self, r: SolicitationMapResult) -> None:
        m, c = r.map, r.checks
        trace_stage(
            self.name,
            r,
            requirements=len(m.requirements),
            mandatory=sum(1 for x in m.requirements if x.mandatory),
            outline_sections=len(m.outline),
            entry_requirements=len(m.entry_requirements),
            later_changes=len(m.later_changes),
            scope_facts=len(m.scope_facts),
            open_questions=len(m.open_questions),
            quotes_not_found=len(c.quotes_not_found),
            review_issues=len(r.review.issues) if r.review else 0,
            rewritten=r.rewritten,
            requirements_before_review=len(r.first_map.requirements) if r.first_map else len(m.requirements),
        )
        bad = c.quotes_not_found
        if bad:
            trace_event(self.name, "quotes-not-in-rfp", level="warn", count=len(bad), items=[q.item for q in bad][:40])
        moved = [q for q in c.quotes if q.status == "in_other_piece"]
        if moved:
            trace_event(self.name, "quotes-cite-wrong-piece", level="warn", count=len(moved), items=[q.item for q in moved][:40])
        if c.unknown_rfp_refs:
            trace_event(
                self.name,
                "unknown-rfp-refs",
                level="warn",
                count=len(c.unknown_rfp_refs),
                items=[f"{i.item}: {i.ref}" for i in c.unknown_rfp_refs][:40],
            )
        if c.scope_numbers_not_in_quote:
            trace_event(self.name, "scope-number-not-in-quote", level="warn", items=c.scope_numbers_not_in_quote)
        if c.narrative_unassigned:
            trace_event(self.name, "requirements-without-a-section", level="warn", items=c.narrative_unassigned)
        if c.outline_unknown_requirement_ids:
            trace_event(
                self.name,
                "outline-cites-unknown-requirements",
                level="warn",
                items=[f"{i.section}: {', '.join(i.ids)}" for i in c.outline_unknown_requirement_ids],
            )
        if c.duplicate_requirement_ids:
            trace_event(self.name, "duplicate-requirement-ids", level="warn", items=c.duplicate_requirement_ids)
        if c.deadline_warning:
            trace_event(self.name, "deadline-check", level="warn", message=c.deadline_warning)
        unresolved = [x for x in r.map.later_changes if not x.resolved]
        if unresolved:
            trace_event(self.name, "unresolved-contradictions", level="warn", items=[x.topic for x in unresolved])
