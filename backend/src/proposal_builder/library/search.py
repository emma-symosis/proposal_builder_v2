"""Finds the right library cards for an RFP: keyword search plus "type of work" matching.

The library is small (about 100–150 cards), so this needs no search service:
- **keyword search** (BM25, the standard ranking formula) finds exact terms such as
  "OSCP" or "Active Directory";
- **type-of-work matching** (config/work_types.yaml) links different words for the same
  work, so "Penetration Testing" finds a card tagged "external network penetration test".
  This is what v1's exact label match got wrong.

Picking past projects and people uses a simple, visible score: same type of work, same
industry, recent, reference agreed, fee known. Each pick carries its reasons, so a person
can see why it was chosen and change it at the plan approval.
Search by meaning (embeddings) can be added later behind the same functions.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from proposal_builder.library.embeddings import Embedder, Weights, cosine
from proposal_builder.models.library import Library, PersonCard, ProjectCard, WorkTypes
from proposal_builder.pipeline.readers.common import normalize_for_match

_WORD = re.compile(r"[a-z0-9][a-z0-9&+.-]*")
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by", "at", "from", "as", "is", "are", "be",
    "will", "shall", "must", "may", "this", "that", "each", "all", "any",
}  # fmt: skip

INDUSTRY_WORDS: dict[str, list[str]] = {
    "utilities": ["utility", "utilities", "electric", "power district", "public power", "water", "energy", "generation", "gas"],
    "banking": ["bank", "banking", "credit union", "financial institution"],
    "healthcare": ["health", "hospital", "medical", "clinic", "hipaa"],
    "education": ["university", "college", "school district", "campus", "student"],
    "public sector": ["city of", "county", "state of", "municipal", "agency", "department of", "authority", "public"],
}


def tokens(text: str) -> list[str]:
    return [w.strip(".-") for w in _WORD.findall(normalize_for_match(text)) if w not in _STOP and len(w) > 1]


def detect_work_types(text: str, work_types: WorkTypes) -> dict[str, int]:
    """Which types of work a text mentions, with how many alias hits each."""
    t = normalize_for_match(text)
    found: dict[str, int] = {}
    for wid, wt in work_types.work_types.items():
        hits = sum(len(alias_regex(a).findall(t)) for a in wt.aliases)
        if hits:
            found[wid] = hits
    return found


def alias_regex(alias: str) -> re.Pattern[str]:
    """Aliases match at the start of a word ("facilit" → "facilities"); short ones ("ot", "soc",
    "api") must be the whole word, so "ot" doesn't match inside "not" or "other"."""
    a = re.escape(normalize_for_match(alias))
    return re.compile(rf"(?<![a-z0-9]){a}(?![a-z0-9])" if len(alias) <= 4 else rf"(?<![a-z0-9]){a}")


def guess_industries(text: str) -> list[str]:
    t = normalize_for_match(text)
    scores = {k: sum(t.count(w) for w in words) for k, words in INDUSTRY_WORDS.items()}
    return [k for k, v in sorted(scores.items(), key=lambda kv: -kv[1]) if v > 0][:2]


@dataclass
class Doc:
    kind: str  # person | project | method | example | sample_report
    id: str
    text: str
    work_types: list[str]
    usable: bool
    title: str


@dataclass
class Hit:
    kind: str
    id: str
    title: str
    score: float
    reasons: list[str] = field(default_factory=list)


SearchMode = Literal["keywords", "meaning", "hybrid"]


class LibrarySearch:
    """Search over every card in the library.

    Without an embedder: keywords (BM25) + type of work — the original ranking.
    With one (`embedder`), three modes:
      - "hybrid" (default): keywords, type of work and meaning, each scaled 0–1 within the
        query's results and weighted by config/search.yaml;
      - "meaning": the embedding model alone;
      - "keywords": the original ranking, for comparison.
    """

    def __init__(
        self,
        lib: Library,
        work_types: WorkTypes,
        *,
        held_out: set[str] | None = None,
        embedder: Embedder | None = None,
        weights: Weights | None = None,
        min_similarity: float = 0.0,
    ) -> None:
        self.lib, self.work_types = lib, work_types
        self.held_out = held_out or set()
        self.embedder, self.weights, self.min_similarity = embedder, weights or Weights(), min_similarity
        docs: list[Doc] = []
        for p in lib.people:
            text = f"{p.name} {p.title} {' '.join(p.certifications)} {' '.join(p.education)} {' '.join(p.industries)} {p.bio}"
            docs.append(Doc("person", p.id, text, p.work_types, p.approved and p.available, f"{p.name}, {p.title}"))
        for j in lib.projects:
            text = f"{j.client} {j.industry} {j.client_size} {j.summary} {' '.join(j.deliverables)} {j.outcome}"
            docs.append(Doc("project", j.id, text, j.work_types, j.approved, j.client))
        for m in lib.methods:
            text = f"{m.title} {m.text} {' '.join(m.steps)} {' '.join(m.standards)} {' '.join(m.deliverables)}"
            docs.append(Doc("method", m.id, text, [m.work_type], True, m.title))
        for e in lib.examples:
            usable = e.source_proposal not in self.held_out
            docs.append(Doc("example", e.id, f"{e.heading} {e.text}", [], usable, f"{e.heading} ({e.source_proposal})"))
        for r in lib.sample_reports:
            docs.append(Doc("sample_report", r.id, r.title, r.work_types, r.approved_for_release, r.title))
        self.docs = docs
        self._tf = [Counter(tokens(d.text)) for d in docs]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = (sum(self._len) / len(self._len)) if docs else 1.0
        df: Counter[str] = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        n = len(docs)
        self._idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
        self._vectors = embedder.embed_documents([d.text for d in docs]) if embedder and docs else []

    def _bm25(self, i: int, q: list[str], k1: float = 1.4, b: float = 0.75) -> float:
        tf, length = self._tf[i], self._len[i]
        s = 0.0
        for w in q:
            f = tf.get(w, 0)
            if f:
                s += self._idf.get(w, 0) * f * (k1 + 1) / (f + k1 * (1 - b + b * length / self._avg))
        return s

    def search(self, query: str, *, kinds: set[str] | None = None, k: int = 5, mode: SearchMode = "hybrid") -> list[Hit]:
        q = tokens(query)
        wanted = detect_work_types(query, self.work_types)
        pool = [i for i, d in enumerate(self.docs) if d.usable and (not kinds or d.kind in kinds)]
        if self.embedder is None or mode == "keywords":
            return self._keyword_search(pool, q, wanted, k)

        qv = self.embedder.embed_query(query)
        sims = {i: cosine(qv, self._vectors[i]) for i in pool}
        kws = {i: self._bm25(i, q) for i in pool}
        top_kw = max(kws.values(), default=0.0) or 1.0
        lo, hi = min(sims.values(), default=0.0), max(sims.values(), default=1.0)
        w = self.weights
        hits: list[Hit] = []
        for i in pool:
            d = self.docs[i]
            sim = sims[i]
            # Scaled 0–1 within this query's candidates; below the configured floor it counts as no match.
            sim_n = 0.0 if sim < self.min_similarity else ((sim - lo) / (hi - lo) if hi > lo else 1.0)
            overlap = [t for t in d.work_types if t in wanted]
            if mode == "meaning":
                score, reasons = sim, [f"meaning {sim:.2f}"]
            else:
                kw_n = kws[i] / top_kw
                score = w.keywords * kw_n + w.work_type * (1.0 if overlap else 0.0) + w.meaning * sim_n
                reasons = [f"keywords {kw_n:.2f}", f"meaning {sim:.2f}"]
                reasons += [f"type of work: {self.work_types.work_types[t].label}" for t in overlap]
            hits.append(Hit(d.kind, d.id, d.title, round(score, 3), reasons))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]

    def _keyword_search(self, pool: list[int], q: list[str], wanted: dict[str, int], k: int) -> list[Hit]:
        hits: list[Hit] = []
        for i in pool:
            d = self.docs[i]
            kw = self._bm25(i, q)
            overlap = [w for w in d.work_types if w in wanted]
            score = kw + 2.0 * len(overlap)
            if score <= 0:
                continue
            reasons = [f"keywords {kw:.1f}"] + [f"type of work: {self.work_types.work_types[w].label}" for w in overlap]
            hits.append(Hit(d.kind, d.id, d.title, round(score, 2), reasons))
        hits.sort(key=lambda h: -h.score)
        return hits[:k]


# ── picks for the plan (Step 4) ──────────────────────────────────────────────────────────


@dataclass
class Pick:
    id: str
    title: str
    score: float
    reasons: list[str]


def rank_projects(lib: Library, wanted: dict[str, int], industries: list[str], today: date) -> list[Pick]:
    picks: list[Pick] = []
    for j in lib.projects:
        if not j.approved:
            continue
        overlap = [w for w in j.work_types if w in wanted]
        if not overlap:
            continue
        reasons = [f"same type of work: {', '.join(overlap)}"]
        score = 3.0 * len(overlap)
        if j.industry in industries:
            score += 2
            reasons.append(f"same industry: {j.industry}")
        last = j.end or j.start
        if last is not None and (today - last).days / 365 <= 2:
            score += 1
            reasons.append("within the last 2 years")
        if j.reference and j.reference.consent_date:
            score += 1
            reasons.append("reference has agreed")
        else:
            reasons.append("reference NOT confirmed")
        if j.fee_usd is not None:
            score += 0.5
        else:
            reasons.append("fee unknown")
        picks.append(Pick(j.id, j.client, score, reasons))
    return sorted(picks, key=lambda p: -p.score)


def rank_people(lib: Library, wanted: dict[str, int], rfp_text: str) -> list[Pick]:
    t = normalize_for_match(rfp_text)
    picks: list[Pick] = []
    for p in lib.people:
        if not p.approved:
            continue
        overlap = [w for w in p.work_types if w in wanted]
        certs = [c for c in p.certifications if re.search(rf"\b{re.escape(c.lower())}\b", t)]
        if not overlap and not certs:
            continue
        score = 3.0 * len(overlap) + 2.0 * len(certs)
        reasons = []
        if overlap:
            reasons.append(f"covers: {', '.join(overlap)}")
        if certs:
            reasons.append(f"certifications the RFP names: {', '.join(certs)}")
        if not p.available:
            reasons.append("NOT available")
            score -= 100
        picks.append(Pick(p.id, f"{p.name}, {p.title}", score, reasons))
    return sorted(picks, key=lambda p: -p.score)


def project_card_text(j: ProjectCard) -> str:
    return f"{j.client} ({j.industry}): {j.summary}"


def person_card_text(p: PersonCard) -> str:
    return f"{p.name}, {p.title}: {p.bio}"
