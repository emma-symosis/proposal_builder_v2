"""Grades library search methods and embedding models on evals/library_search.yaml.

For every case, each method searches the library and we record where the first expected
card landed. Scores:
- **top-1**: share of cases where an expected card came first;
- **top-3**: … in the first three (the pipeline shows the writer and reviewer a handful);
- **MRR**: average of 1/position of the first hit (1.0 = always first; 0.5 = usually second).
Cases with no good answer aren't scored; the report shows what each method suggested.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from proposal_builder.library.embeddings import Embedder, SearchConfig
from proposal_builder.library.search import LibrarySearch, SearchMode
from proposal_builder.models.library import Library, WorkTypes


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    query: str
    kinds: list[str]
    expect: list[str] = []
    no_good_answer: bool = False


class CaseSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cases: list[Case]


def load_cases(path: Path) -> list[Case]:
    return CaseSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).cases


@dataclass
class MethodResult:
    name: str
    ranks: dict[str, int | None] = field(default_factory=dict)  # case id → position of first hit (1-based) or None
    tops: dict[str, list[str]] = field(default_factory=dict)  # case id → top-3 ids
    seconds: float = 0.0

    def scored(self, cases: list[Case]) -> list[int | None]:
        return [self.ranks[c.id] for c in cases if not c.no_good_answer]

    def top(self, cases: list[Case], n: int) -> float:
        r = self.scored(cases)
        return sum(1 for x in r if x is not None and x <= n) / len(r) if r else 0.0

    def mrr(self, cases: list[Case]) -> float:
        r = self.scored(cases)
        return sum(1 / x for x in r if x) / len(r) if r else 0.0


def run_method(name: str, search: LibrarySearch, mode: SearchMode, cases: list[Case]) -> MethodResult:
    res = MethodResult(name)
    start = time.monotonic()
    for c in cases:
        hits = search.search(c.query, kinds=set(c.kinds), k=10, mode=mode)
        ids = [h.id for h in hits]
        res.tops[c.id] = ids[:3]
        res.ranks[c.id] = next((i + 1 for i, x in enumerate(ids) if x in c.expect), None)
    res.seconds = time.monotonic() - start
    return res


def evaluate(
    lib: Library,
    work_types: WorkTypes,
    cases: list[Case],
    embedders: dict[str, Embedder],
    cfg: SearchConfig,
) -> list[MethodResult]:
    results = [run_method("keywords + type of work (current)", LibrarySearch(lib, work_types), "keywords", cases)]
    for name, emb in embedders.items():
        start = time.monotonic()
        search = LibrarySearch(
            lib, work_types, embedder=emb, weights=cfg.weights, min_similarity=cfg.meaning_search.min_similarity
        )
        index_s = time.monotonic() - start
        short = name.split("/")[-1]
        m = run_method(f"{short} — meaning only", search, "meaning", cases)
        h = run_method(f"{short} — combined", search, "hybrid", cases)
        m.seconds += index_s
        results += [m, h]
    return results


def report_markdown(results: list[MethodResult], cases: list[Case], *, library: str, case_file: str) -> str:
    scored = [c for c in cases if not c.no_good_answer]
    groups = {
        "RFP wording": [c for c in scored if not any(t in c.id for t in ("paraphrase", "acronym"))],
        "everyday rewording": [c for c in scored if "paraphrase" in c.id],
        "acronyms / exact terms": [c for c in scored if "acronym" in c.id],
    }
    out = [
        "# Library search comparison\n",
        f"*{len(scored)} scored cases ({case_file}) on {library}.*\n",
        "**top-3** = the right card was among the first three results. **MRR** = 1.0 if always first, 0.5 if usually second.\n",
        "| Method | top-1 | top-3 | MRR | " + " | ".join(f"top-3: {g} ({len(cs)})" for g, cs in groups.items()) + " | seconds |",
        "|---|---:|---:|---:|" + "---:|" * len(groups) + "---:|",
    ]
    for r in sorted(results, key=lambda r: (-r.top(scored, 3), -r.mrr(scored))):
        cells = [f"{r.top(cs, 3):.0%}" if cs else "—" for cs in groups.values()]
        out.append(
            f"| {r.name} | {r.top(scored, 1):.0%} | {r.top(scored, 3):.0%} | {r.mrr(scored):.2f} | "
            + " | ".join(cells)
            + f" | {r.seconds:.1f} |"
        )

    out.append("\n## Misses (right card not in the top 3)\n")
    out.append("| Case | Query | Expected | " + " | ".join(r.name for r in results) + " |")
    out.append("|---|---|---|" + "---|" * len(results))
    for c in scored:
        if all((r.ranks[c.id] or 99) <= 3 for r in results):
            continue
        cells = ["✓" if (r.ranks[c.id] or 99) <= 3 else "✗ " + ", ".join(r.tops[c.id]) for r in results]
        out.append(f"| {c.id} | {c.query[:70]} | {', '.join(c.expect)} | " + " | ".join(cells) + " |")

    nothing = [c for c in cases if c.no_good_answer]
    if nothing:
        out.append("\n## No good answer in the library (what each method suggested)\n")
        out.append("| Case | Query | " + " | ".join(r.name for r in results) + " |")
        out.append("|---|---|" + "---|" * len(results))
        for c in nothing:
            out.append(f"| {c.id} | {c.query[:70]} | " + " | ".join(", ".join(r.tops[c.id]) or "—" for r in results) + " |")
    return "\n".join(out) + "\n"
