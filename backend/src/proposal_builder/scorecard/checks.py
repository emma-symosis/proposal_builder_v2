"""The scorecard's code checks — free to run, no AI.

Each check measures one trait of a good proposal (from the Nov 2026 sample review) and
returns a `Check` with a number, the target, and pass / warn / fail. Checks that need the
Step 2 solicitation map, the Step 1 file list, or a per-RFP test case report "n/a" when
that input is missing, rather than guessing.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from proposal_builder.config.business import Budgets, FactSheet
from proposal_builder.models.rfp import IngestResult
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.pipeline.readers.common import normalize_for_match
from proposal_builder.scorecard.document import ProposalDoc
from proposal_builder.scorecard.models import Check, ScorecardRules


@dataclass
class ScopeNumber:
    """One of the client's own scope figures, e.g. 600 live IP addresses. Found when every
    term of one `match` group appears inside a single paragraph or table row."""

    id: str
    match: list[list[str]]


@dataclass
class ScoreInputs:
    doc: ProposalDoc
    rules: ScorecardRules
    budgets: Budgets
    facts: FactSheet
    smap: SolicitationMap | None = None
    ingest: IngestResult | None = None
    client_names: list[str] = field(default_factory=list)
    scope_numbers: list[ScopeNumber] = field(default_factory=list)
    today: date = field(default_factory=date.today)


def _per_1k(count: int, words: int) -> float:
    return round(count * 1000 / words, 2) if words else 0.0


def _snip(text: str, start: int, end: int, pad: int = 40) -> str:
    return " ".join(text[max(0, start - pad) : end + pad].split())


def _words_regex(words: list[str]) -> re.Pattern[str]:
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")\b", re.I)


# ── 1. Follows the RFP ──────────────────────────────────────────────────────────────────

_STOP = {
    "the",
    "and",
    "of",
    "a",
    "an",
    "for",
    "to",
    "in",
    "on",
    "with",
    "respondent",
    "respondents",
    "proposal",
    "section",
    "our",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z]+", normalize_for_match(text))
    return {w for w in words if len(w) > 1 and w not in _STOP}


def heading_matches(required: str, actual: str) -> bool:
    """A proposal heading answers a required heading when it contains at least 60% of the
    required heading's meaningful words ("Respondent's Service Plan/Timeline" →
    "6. Service Plan and Timeline")."""
    want = _tokens(required)
    return bool(want) and len(want & _tokens(actual)) / len(want) >= 0.6


def check_structure(inp: ScoreInputs) -> list[Check]:
    if inp.smap is None:
        return [
            Check(
                id="structure.required_sections",
                group="structure",
                label="Required sections present, in order",
                status="n/a",
                details=["No solicitation map given (use --map)."],
            )
        ]
    headings = inp.doc.headings
    required = [s for s in inp.smap.outline if s.required_by_rfp]
    found: list[tuple[str, int | None, str]] = []
    for s in required:
        hit = next(((i, b.text) for i, b in headings if heading_matches(s.heading, b.text)), None)
        found.append((s.heading, hit[0] if hit else None, hit[1] if hit else ""))
    present = [(h, pos) for h, pos, _ in found if pos is not None]
    out_of_order = [
        h
        for (h, pos), (_, prev) in zip(present[1:], present, strict=False)
        if pos is not None and prev is not None and pos < prev
    ]
    missing = [h for h, pos, _ in found if pos is None]
    n_req = len(required)
    checks = [
        Check(
            id="structure.required_sections",
            group="structure",
            label="Sections the RFP requires are present (as headings)",
            value=f"{len(present)}/{n_req}",
            target=f"{n_req}/{n_req}",
            status="n/a" if not n_req else "pass" if not missing else "fail",
            details=[f"missing: {h}" for h in missing] + [f"'{h}' → '{t}'" for h, pos, t in found if pos is not None],
        ),
        Check(
            id="structure.section_order",
            group="structure",
            label="Required sections appear in the RFP's order",
            value=len(out_of_order),
            target="0 out of order",
            status="n/a" if len(present) < 2 else "pass" if not out_of_order else "fail",
            details=[f"out of order: {h}" for h in out_of_order],
        ),
    ]
    # Addenda and Q&A acknowledged by the proposal.
    if inp.ingest is not None:
        text = inp.doc.text
        later = [d for d in inp.ingest.documents if d.role in ("addendum", "qa")]
        acked, details = 0, []
        for d in later:
            if d.role == "addendum":
                num = rf"\s*(?:no\.?|number|#)?\s*{d.addendum_number}\b" if d.addendum_number else ""
                ok = re.search(rf"\baddend(?:um|a){num}", text, re.I) is not None
            else:
                ok = re.search(r"\b(q\s*&\s*a|questions? and answers?|clarifications?)\b", text, re.I) is not None
            acked += ok
            details.append(f"{'✓' if ok else '✗'} {d.filename}")
        checks.append(
            Check(
                id="structure.later_documents_acknowledged",
                group="structure",
                label="Addenda and Q&A are acknowledged",
                value=f"{acked}/{len(later)}",
                target=f"{len(later)}/{len(later)}",
                status="n/a" if not later else "pass" if acked == len(later) else "warn",
                details=details,
            )
        )
    # A requirements crosswalk table (requirement → where it's answered).
    rows = [b.text for b in inp.doc.blocks if b.kind == "table_row"]
    crosswalk = [
        r for r in rows if re.search(r"requirement", r, re.I) and re.search(r"section|response|location|where|reference", r, re.I)
    ]
    checks.append(
        Check(
            id="structure.requirements_crosswalk",
            group="structure",
            label="Has a requirements checklist table",
            value="yes" if crosswalk else "no",
            target="yes",
            status="pass" if crosswalk else "warn",
            details=crosswalk[:3],
        )
    )
    return checks


# ── 2. Written for this client ──────────────────────────────────────────────────────────


def _client_regex(names: list[str]) -> re.Pattern[str] | None:
    parts = []
    for n in names:
        n = n.strip()
        if not n:
            continue
        # Acronyms ("LES") must match in capitals; names ("Lincoln Electric") in any case.
        parts.append(rf"\b{re.escape(n)}\b" if n.isupper() else rf"(?i:\b{re.escape(n)}\b)")
    return re.compile("|".join(parts)) if parts else None


def check_client(inp: ScoreInputs) -> list[Check]:
    t = inp.rules.thresholds
    doc = inp.doc
    rx = _client_regex(inp.client_names)
    checks: list[Check] = []
    if rx is None:
        checks.append(
            Check(
                id="client.mentions_per_1k",
                group="client",
                label="Client named per 1,000 words",
                status="n/a",
                details=["No client name given (test case `client_names` or --client)."],
            )
        )
    else:
        n = len(rx.findall(doc.text))
        rate = _per_1k(n, doc.words)
        checks.append(
            Check(
                id="client.mentions_per_1k",
                group="client",
                label="Client named per 1,000 words",
                value=rate,
                target=f"≥ {t.client_mentions_per_1k_min}",
                status="pass" if rate >= t.client_mentions_per_1k_min else "fail",
                details=[f"{n} mentions in {doc.words:,} words"],
            )
        )
        body = [s for s in doc.sections if s.heading != "(front matter)" and s.prose_words + s.table_words >= 50]
        naming = [s for s in body if rx.search(s.text)]
        share = round(len(naming) / len(body), 2) if body else 0.0
        checks.append(
            Check(
                id="client.sections_naming_client",
                group="client",
                label="Top-level sections that name the client",
                value=f"{len(naming)}/{len(body)}",
                target=f"≥ {t.sections_naming_client_min:.0%}",
                status="n/a" if not body else "pass" if share >= t.sections_naming_client_min else "warn",
                details=[f"never names the client: {s.heading}" for s in body if s not in naming],
            )
        )
    if not inp.scope_numbers:
        checks.append(
            Check(
                id="client.scope_numbers_echoed",
                group="client",
                label="Client's scope numbers repeated back",
                status="n/a",
                details=["No scope numbers in the test case (`scope_numbers`)."],
            )
        )
    else:
        units = [normalize_for_match(b.text) for b in doc.blocks]
        hit, details = 0, []
        for s in inp.scope_numbers:
            ok = any(all(normalize_for_match(term) in u for term in group) for group in s.match for u in units)
            hit += ok
            details.append(f"{'✓' if ok else '✗'} {s.id}")
        share = hit / len(inp.scope_numbers)
        checks.append(
            Check(
                id="client.scope_numbers_echoed",
                group="client",
                label="Client's scope numbers repeated back",
                value=f"{hit}/{len(inp.scope_numbers)}",
                target=f"≥ {t.scope_numbers_echoed_min:.0%}",
                status="pass" if share >= t.scope_numbers_echoed_min else "fail",
                details=details,
            )
        )
    return checks


# ── 3. Facts are right ──────────────────────────────────────────────────────────────────

_FOUNDED = re.compile(r"\b(?:founded|established|incorporated|in business since)\b\D{0,25}?\b((?:19|20)\d{2})\b", re.I)
_HEADCOUNT = re.compile(
    r"(?<![\d,.])\b(\d{1,4})\+?\s+(?:full[- ]time\s+)?(?:employees|staff members|professionals on staff)\b", re.I
)
_OWN_COMPANY = re.compile(r"\b(Symosis|we|our)\b", re.I)
_UEI = re.compile(r"\bUEI\b\W{0,15}([A-Z0-9]{12})\b")
_CAGE = re.compile(r"\bCAGE(?: code)?\b\W{0,15}([A-Z0-9]{5})\b", re.I)
_DOLLARS = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:k|m|million|thousand))?", re.I)


def _fact_value(facts: FactSheet, key: str) -> object:
    f = facts.company.get(key)
    return f.value if f else None


def _pricing_is_separate(smap: SolicitationMap | None) -> bool:
    if smap is None:
        return False
    if any(re.search(r"cost|pric", v, re.I) for v in smap.rules.volumes) and len(smap.rules.volumes) > 1:
        return True
    return any(r.kind == "pricing" and re.search(r"separate", f"{r.quote} {r.summary}", re.I) for r in smap.requirements)


def check_facts(inp: ScoreInputs) -> list[Check]:
    text, facts = inp.doc.text, inp.facts
    checks: list[Check] = []

    def compare(cid: str, label: str, found: list[str], known: object) -> Check:
        distinct = sorted(set(found))
        if not distinct:
            return Check(id=cid, group="facts", label=label, value="not stated", status="info")
        if known is None:
            status = "warn" if len(distinct) > 1 else "info"
            return Check(
                id=cid,
                group="facts",
                label=label,
                value=", ".join(distinct),
                target="facts.yaml has no value",
                status=status,
                details=["The document disagrees with itself."] if len(distinct) > 1 else [],
            )
        wrong = [v for v in distinct if v != str(known)]
        return Check(
            id=cid,
            group="facts",
            label=label,
            value=", ".join(distinct),
            target=f"{known} (facts.yaml)",
            status="fail" if wrong else "pass",
            details=[f"doesn't match the fact sheet: {v}" for v in wrong],
        )

    checks.append(
        compare(
            "facts.founded_year",
            "Founding year",
            [m.group(1) for m in _FOUNDED.finditer(text)],
            _fact_value(facts, "founded_year"),
        )
    )
    # Only sentences about Symosis itself — reference clients' sizes ("2,100 employees") are fine.
    own = [b.text for b in inp.doc.blocks if _OWN_COMPANY.search(b.text)]
    checks.append(
        compare(
            "facts.headcount",
            "Headcount",
            [m.group(1) for t in own for m in _HEADCOUNT.finditer(t)],
            _fact_value(facts, "headcount"),
        )
    )
    checks.append(compare("facts.uei", "UEI", _UEI.findall(text), _fact_value(facts, "uei")))
    checks.append(
        compare("facts.cage_code", "CAGE code", [c.upper() for c in _CAGE.findall(text)], _fact_value(facts, "cage_code"))
    )

    expired: list[str] = []
    for p in facts.insurance.policies:
        if p.expires and p.expires < inp.today and p.policy_number and p.policy_number in text:
            expired.append(f"{p.type} policy {p.policy_number} expired {p.expires.isoformat()}")
    for c in facts.certifications:
        if c.expires and c.expires < inp.today and c.name.lower() in text.lower():
            expired.append(f"{c.name} expired {c.expires.isoformat()}")
    checks.append(
        Check(
            id="facts.expired_items",
            group="facts",
            label="No expired insurance or certifications presented",
            value=len(expired),
            target="0",
            status="fail" if expired else "pass",
            details=expired,
        )
    )

    amounts = [(m.group(0), _snip(text, m.start(), m.end())) for m in _DOLLARS.finditer(text)]
    separate = _pricing_is_separate(inp.smap)
    checks.append(
        Check(
            id="facts.dollar_amounts",
            group="facts",
            label="Dollar amounts in this document" + (" (RFP wants pricing in a separate file)" if separate else ""),
            value=len(amounts),
            target="0 prices (reference fees the RFP asks for are fine)" if separate else "",
            status=("warn" if amounts else "pass") if separate else "info",
            details=[f"{a}: …{s}…" for a, s in amounts[:15]],
        )
    )
    return checks


# ── 4. Clean ────────────────────────────────────────────────────────────────────────────

_PLACEHOLDER = re.compile(r"\{\{[^{}\n]{1,80}\}\}")
_NEEDS = re.compile(r"\[NEEDS:[^\]\n]{0,120}\]")
_ACRONYM = re.compile(r"\b([A-Z][A-Z0-9&]{1,5})s?\b")
_DEFINED = re.compile(r"\(([A-Z][A-Z0-9&]{1,5})s?\)")
# Everyday abbreviations, degrees, states and proper names an evaluator won't expect spelled out.
_COMMON_ACRONYMS = {
    "US",
    "USA",
    "LLC",
    "INC",
    "PDF",
    "IT",
    "AM",
    "PM",
    "CST",
    "PST",
    "EST",
    "CEO",
    "CTO",
    "CISO",
    "ID",
    "OK",
    "TBD",
    "TODO",
    "II",
    "III",
    "IV",
    "BS",
    "BA",
    "MS",
    "MA",
    "MBA",
    "PHD",
    "CA",
    "NY",
    "NE",
    "TX",
    "DEF",
    "CON",
}


def check_hygiene(inp: ScoreInputs) -> list[Check]:
    doc, rules, t = inp.doc, inp.rules, inp.rules.thresholds
    text = doc.text
    checks: list[Check] = []

    hits: list[str] = []
    for pattern in rules.leftover_markers:
        for m in re.finditer(pattern, text):
            hits.append(f"'{m.group(0)}': …{_snip(text, m.start(), m.end())}…")
    checks.append(
        Check(
            id="hygiene.leftover_markers",
            group="hygiene",
            label="Leftover notes and editing instructions",
            value=len(hits),
            target="0",
            status="pass" if not hits else "fail",
            details=hits[:25],
        )
    )

    ph = _PLACEHOLDER.findall(text)
    checks.append(
        Check(
            id="hygiene.unfilled_placeholders",
            group="hygiene",
            label="Unfilled {{placeholders}}",
            value=len(ph),
            target="0",
            status="pass" if not ph else "fail",
            details=sorted(set(ph))[:25],
        )
    )

    needs = _NEEDS.findall(text)
    checks.append(
        Check(
            id="hygiene.needs_markers",
            group="hygiene",
            label="[NEEDS: …] gaps (expected in a draft; must be 0 in the client copy)",
            value=len(needs),
            target="0 in the client copy",
            status="info" if needs else "pass",
            details=needs[:25],
        )
    )

    hedge = len(_words_regex(rules.word_lists.hedging).findall(text))
    rate = _per_1k(hedge, doc.words)
    checks.append(
        Check(
            id="hygiene.hedging_per_1k",
            group="hygiene",
            label="Nervous wording per 1,000 words",
            value=rate,
            target=f"≤ {t.hedging_per_1k_max}",
            status="pass" if rate <= t.hedging_per_1k_max else "fail",
            details=[f"{hedge} hits"],
        )
    )

    hype_hits = _words_regex(rules.word_lists.hype).findall(text)
    rate = _per_1k(len(hype_hits), doc.words)
    checks.append(
        Check(
            id="hygiene.hype_per_1k",
            group="hygiene",
            label="Marketing words per 1,000 words",
            value=rate,
            target=f"≤ {t.hype_per_1k_max}",
            status="pass" if rate <= t.hype_per_1k_max else "fail",
            details=[f"{w}: {n}" for w, n in Counter(h.lower() for h in hype_hits).most_common(10)],
        )
    )

    paras = [" ".join(p.split()) for p in doc.paragraphs() if len(p.split()) >= t.duplicate_paragraph_min_words]
    dups = [p for p, n in Counter(paras).items() if n > 1]
    checks.append(
        Check(
            id="hygiene.duplicate_paragraphs",
            group="hygiene",
            label="Paragraphs repeated word for word",
            value=len(dups),
            target="0",
            status="pass" if not dups else "fail",
            details=[p[:120] + "…" for p in dups[:5]],
        )
    )

    # Acronyms used without ever being spelled out — only a failure when the RFP demands it.
    defined = set(_DEFINED.findall(text))
    client = {n for n in inp.client_names if n.isupper()}
    # All-capitals lines (cover titles, banners) are skipped: every word there looks like an acronym.
    mixed = "\n".join(b.text for b in doc.blocks if not b.text.isupper())
    undefined = sorted(
        {
            a
            for a in _ACRONYM.findall(mixed)
            if a not in defined and a not in _COMMON_ACRONYMS and a not in client and not any(ch.isdigit() for ch in a)
        }
    )
    demanded = inp.smap is not None and any(re.search(r"acronym", r.quote, re.I) for r in inp.smap.requirements)
    checks.append(
        Check(
            id="hygiene.acronyms_not_spelled_out",
            group="hygiene",
            label="Acronyms never spelled out" + (" (the RFP requires spelling them out)" if demanded else ""),
            value=len(undefined),
            target="0" if demanded else "",
            status=("pass" if not undefined else "warn") if demanded else "info",
            details=[", ".join(undefined[:40])] if undefined else [],
        )
    )
    return checks


# ── 5. Right size ───────────────────────────────────────────────────────────────────────


def word_budget(inp: ScoreInputs) -> tuple[int | None, str]:
    """The prose budget the plan step would set: page limit × words per page, else the
    default for the proposal type."""
    b, smap = inp.budgets, inp.smap
    if smap is None:
        return None, "no solicitation map, so no budget"
    if smap.rules.page_limit_pages > 0:
        return b.words_for_pages(smap.rules.page_limit_pages), f"{smap.rules.page_limit_pages}-page limit × {b.words_per_page}"
    pt = b.proposal_types.get(smap.proposal_type)
    if pt is None:
        return None, f"no budget for proposal type '{smap.proposal_type}'"
    if pt.default_total_words:
        return pt.default_total_words, f"default for {pt.label}"
    if pt.words_per_item:
        items = sum(1 for r in smap.requirements if r.kind == "narrative")
        return pt.words_per_item.max * items, f"{items} items × {pt.words_per_item.max} words"
    return None, "no budget"


def check_length(inp: ScoreInputs) -> list[Check]:
    doc = inp.doc
    budget, why = word_budget(inp)
    tol = inp.budgets.overrun_tolerance
    if budget is None:
        status, target = "info", why
    else:
        ratio = doc.prose_words / budget
        status = "pass" if ratio <= 1 + tol else "warn" if ratio <= 1.5 else "fail"
        target = f"≤ {budget:,} words of paragraphs ({why}; +{tol:.0%} allowed)"
    return [
        Check(
            id="length.prose_words",
            group="length",
            label="Words in paragraphs (tables counted separately)",
            value=doc.prose_words,
            target=target,
            status=status,
            details=[
                f"{doc.table_words:,} more words in tables · {doc.words:,} total · "
                f"≈{inp.budgets.pages_for_words(doc.words)} pages at {inp.budgets.words_per_page} words/page"
            ],
        ),
        Check(id="length.table_words", group="length", label="Words in tables", value=doc.table_words, status="info"),
    ]


def run_code_checks(inp: ScoreInputs) -> list[Check]:
    return [*check_structure(inp), *check_client(inp), *check_facts(inp), *check_hygiene(inp), *check_length(inp)]
