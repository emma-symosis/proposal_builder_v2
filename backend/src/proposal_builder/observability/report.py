"""Builds REPORT.md (readable) and metrics.json (comparable numbers) from a trace folder.

Metric names are the same as v1's `lib/trace-report.ts`, so `pipeline compare` can put a v1
run and a v2 run side by side. Metrics a pipeline doesn't produce are null (v2 has no
"chunks", for instance). v2-only metrics are added with new names, never by renaming.

Each stage can register a renderer for its own report section; stages without one still
appear in the stage table. Add a renderer when you build a stage.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from proposal_builder.observability.problems import problems_from

Json = dict[str, Any]

# The full v1 metric list (lib/trace-report.ts). Do not rename — add new keys instead.
V1_METRIC_KEYS: list[str] = [
    "traceVersion",
    "pipelineLabel",
    "gitCommit",
    "ingest.files",
    "ingest.chunksProduced",
    "ingest.chunksAnalysed",
    "ingest.chunksDroppedByCap",
    "extraction.chunksFailed",
    "extraction.chunksEmptyNoToolCall",
    "extraction.chunksTruncated",
    "requirements.raw",
    "requirements.malformed",
    "requirements.duplicatesMerged",
    "requirements.kept",
    "qa.duplicatesWithDifferentAnswer",
    "metadata.conflictingFields",
    "plan.sections",
    "plan.totalWordBudget",
    "plan.estimatedPages",
    "plan.pageLimitPages",
    "plan.unassignedRequirements",
    "plan.unknownRequirementIds",
    "plan.prescribedSectionsMissing",
    "plan.conflictsFlagged",
    "review.saves",
    "review.approved",
    "review.rejectedRequirements",
    "review.rejectedButAssigned",
    "drafting.sections",
    "drafting.failed",
    "drafting.totalWords",
    "drafting.estimatedPages",
    "drafting.overBudgetSections",
    "drafting.needsInputMarkers",
    "drafting.sectionsWithoutLibrarySources",
    "drafting.sectionAttempts",
    "humanEdits.count",
    "export.sectionsMissingFromPackage",
    "export.artifactsReady",
    "llm.calls",
    "llm.errors",
    "llm.truncated",
    "llm.missingToolCall",
    "llm.inputTokens",
    "llm.outputTokens",
    "warnings.count",
]


def _read_events(run_dir: Path) -> list[Json]:
    p = run_dir / "events.jsonl"
    if not p.exists():
        return []
    out: list[Json] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _snapshot(run_dir: Path, file: str | None) -> Any:
    if not file:
        return None
    try:
        return json.loads((run_dir / file).read_text(encoding="utf-8"))["data"]
    except (OSError, ValueError, KeyError):
        return None


def latest_snapshot(run_dir: Path, events: list[Json], stage: str) -> Any:
    snaps = [e for e in events if e.get("event") == "snapshot" and e.get("stage") == stage]
    return _snapshot(run_dir, snaps[-1].get("file")) if snaps else None


def _cell(v: Any, limit: int = 90) -> str:
    s = "" if v is None else v if isinstance(v, str) else json.dumps(v, default=str)
    s = " ".join(s.split()).replace("|", "\\|")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_None._\n"
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    lines += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return "\n".join(lines) + "\n"


# ── stage-specific sections ─────────────────────────────────────────────────────────────


def _render_ingest(data: Json) -> str:
    docs = data.get("documents", [])
    rows = []
    for d in docs:
        nodes = d.get("nodes", [])
        numbered = sum(1 for n in nodes if n.get("ref"))
        rows.append(
            [
                d.get("order"),
                d["filename"],
                d.get("role"),
                d["status"],
                f"{d.get('pages') or ''}{'~' if d.get('pages_approximate') else ''}",
                len(nodes),
                f"{round(100 * numbered / len(nodes))}%" if nodes else "",
                d.get("tables", 0),
                sum(1 for n in nodes if n.get("kind") == "qa_item"),
                len(d.get("form_fields", [])),
                len(d.get("warnings", [])),
                d.get("message"),
            ]
        )
    out = [
        "Files in newest-wins order (`#`). Pages marked `~` are approximate (Word files).\n",
        table(
            ["#", "File", "Role", "Status", "Pages", "Pieces", "Numbered", "Tables", "Q&A", "Form fields", "Warnings", "Message"],
            rows,
        ),
    ]
    warned = [d for d in docs if d.get("warnings")]
    if warned:
        out.append("\n**Reader warnings**\n")
        for d in warned:
            for w in d["warnings"]:
                out.append(f"- `{d['filename']}`: {w}")
        out.append("")
    out.append("\n**Outline as read** (headings and numbered items, first two levels) — check this against the RFP.\n")
    for d in docs:
        items = [n for n in d.get("nodes", []) if n.get("kind") == "heading" or (n.get("ref") and n.get("kind") != "table_row")]
        items = [n for n in items if (n.get("level") or 1) <= 2]
        if not items:
            continue
        out.append(f"<details><summary>{d['filename']} — {len(items)} item(s)</summary>\n")
        for n in items[:60]:
            indent = "  " * max((n.get("level") or 1) - 1, 0)
            text = " ".join(n.get("text", "").split())
            out.append(f"{indent}- p{n.get('page') or '?'} `{n.get('ref') or '—'}` {text[:100]}")
        if len(items) > 60:
            out.append(f"- … {len(items) - 60} more")
        out.append("\n</details>\n")
    return "\n".join(out) + "\n"


def _render_solicitation_map(data: Json) -> str:
    m, c = data.get("map", {}), data.get("checks", {})
    reqs = m.get("requirements", [])
    quote_status = {q["item"]: q["status"] for q in c.get("quotes", [])}
    mark = {"ok": "✓", "in_other_piece": "≈ other piece", "not_found": "✗ NOT IN RFP", "unknown_piece": "✗ unknown piece"}
    kinds: dict[str, int] = {}
    for r in reqs:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    rules = m.get("rules", {})
    problems = sum(1 for q in c.get("quotes", []) if q["status"] != "ok")
    prompt = data.get("prompt", {})
    out = [
        f"Prompt `{prompt.get('name')}` v{prompt.get('version')} · input {data.get('input_chars', 0):,} characters"
        f" · proposal type **{m.get('proposal_type')}**"
        f" · outline prescribed by RFP: **{m.get('response_outline_prescribed')}**\n",
        f"- **{len(reqs)} requirements** ({sum(1 for r in reqs if r['mandatory'])} mandatory) — "
        + ", ".join(f"{k}: {v}" for k, v in sorted(kinds.items())),
        f"- Quotes checked against the RFP: **{len(c.get('quotes', [])) - problems} exact**, {problems} with problems",
        f"- Q&A items cited: {c.get('qa_items_cited')} of {c.get('qa_items_total')}"
        f" · numbered RFP items not cited by any requirement: {len(c.get('numbered_items_not_cited', []))}",
        f"- Written-answer requirements with no outline section: {len(c.get('narrative_unassigned', []))}"
        f" · unknown RFP refs: {len(c.get('unknown_rfp_refs', []))}",
    ]
    if c.get("deadline_warning"):
        out.append(f"- ⚠ {c['deadline_warning']}")
    out.append("\n**Submission rules**\n")
    out.append(table(["Rule", "Value"], [[k, v] for k, v in rules.items()]))
    out.append("\n**Response outline**\n")
    out.append(
        table(
            ["Ref", "Heading", "Required by RFP", "Kind", "Requirements", "Source"],
            [
                [
                    s.get("rfp_ref"),
                    s["heading"],
                    s["required_by_rfp"],
                    s["section_kind"],
                    len(s.get("requirement_ids", [])),
                    s.get("source_piece"),
                ]
                for s in m.get("outline", [])
            ],
        )
    )
    out.append("\n**Entry requirements (pass/fail)**\n")
    out.append(
        table(
            ["Ref", "Summary", "Source", "Quote check"],
            [
                [e.get("rfp_ref"), e["summary"], e["source_piece"], mark.get(quote_status.get(f"Entry{i}", ""), "")]
                for i, e in enumerate(m.get("entry_requirements", []), start=1)
            ],
        )
    )
    out.append("\n**Evaluation**\n")
    out.append(
        table(
            ["Criterion", "Points", "Weight text", "Source"],
            [[e["name"], e.get("points"), e.get("weight_text"), e.get("source_piece")] for e in m.get("evaluation", [])],
        )
    )
    out.append("\n**Changes made by later documents**\n")
    out.append(
        table(
            ["Topic", "Resolved", "Change", "Earlier → later"],
            [
                [x["topic"], x["resolved"], x["summary"], f"{x.get('earlier_piece') or '—'} → {x['later_piece']}"]
                for x in m.get("later_changes", [])
            ],
        )
    )
    out.append("\n**Open questions for a person**\n")
    out.extend(f"- {q}" for q in m.get("open_questions", []) or ["_None._"])
    out.append(f"\n<details><summary>All {len(reqs)} requirements</summary>\n")
    out.append(
        table(
            ["Id", "Ref", "Kind", "Must", "Summary", "Source", "Quote check"],
            [
                [
                    r["id"],
                    r.get("rfp_ref"),
                    r["kind"],
                    "yes" if r["mandatory"] else "",
                    r["summary"],
                    r["source_piece"],
                    mark.get(quote_status.get(r["id"], ""), ""),
                ]
                for r in reqs
            ],
        )
    )
    out.append("</details>\n")
    bad = [q for q in c.get("quotes", []) if q["status"] != "ok"]
    if bad:
        out.append("\n**Quote problems** (✗ = text not found anywhere in the RFP — possible invention)\n")
        out.append(
            table(
                ["Item", "Cited piece", "Status", "Actually found in"],
                [[q["item"], q["source_piece"], mark[q["status"]], q.get("found_in")] for q in bad],
            )
        )
    uncited = c.get("numbered_items_not_cited", [])
    if uncited:
        out.append(
            f"\n<details><summary>{len(uncited)} numbered RFP items not cited by any requirement (glance for misses)</summary>\n"
        )
        out.append(
            table(["Piece", "File", "Ref", "Text"], [[u["piece"], u["filename"], u["ref"], u["text"]] for u in uncited[:150]])
        )
        out.append("</details>\n")
    return "\n".join(out) + "\n"


def _render_map_review(data: Json) -> str:
    r = data.get("review")
    if not r:
        return ""
    out = ["\n### Second reader's check\n", f"**Verdict:** {r.get('verdict', '')}\n"]
    work = r.get("work", [])
    if work:
        out.append("**What the client is buying** (read from the RFP before looking at the map)\n")
        out.append(
            table(
                ["Kind", "Ref", "Work", "Covered by"],
                [[w["kind"], w.get("rfp_ref", ""), w["what"], w.get("requirement_id") or "✗ nothing"] for w in work],
            )
        )
    issues = r.get("issues", [])
    out.append(f"\n**Problems found: {len(issues)}**\n")
    if issues:
        out.append(
            table(
                ["Kind", "Req", "Problem", "Fix"],
                [[i["kind"], i.get("requirement_id", ""), i["problem"], i["fix"]] for i in issues],
            )
        )
    ch = data.get("review_changes") or {}
    if data.get("rewritten") and ch:
        out.append("\n**The rewrite** (first map → rewritten map)\n")
        rows = [
            ["Requirements", *ch.get("requirements", ["", ""])],
            ["Pass/fail must-haves", *ch.get("entry_requirements", ["", ""])],
            ["Scoring criteria", *ch.get("scoring_criteria", ["", ""])],
            ["Scope figures", *ch.get("scope_facts", ["", ""])],
            ["Deadline", *ch.get("deadline", ["", ""])],
            ["Quotes not found in the RFP", *ch.get("quotes_not_found", ["", ""])],
        ]
        out.append(table(["", "First", "Rewritten"], rows))
        for label, key in [("Added", "added"), ("Removed", "removed"), ("Relabelled", "relabelled")]:
            items = ch.get(key) or []
            if items:
                out += [f"\n{label} ({len(items)}):", *[f"- {x}" for x in items[:60]]]
    elif not issues:
        out.append("No rewrite needed.")
    return "\n".join(out) + "\n"


def _render_scope(data: Json) -> str:
    mp = data.get("map", {})
    head = f"\n### The client: {mp.get('client_name') or '?'}"
    if mp.get("client_short_names"):
        head += f" ({', '.join(mp['client_short_names'])})"
    rows = [[f.get("number"), f.get("what"), f.get("source_piece"), f.get("quote")] for f in mp.get("scope_facts", [])]
    return (
        head
        + "\n\n**Scope figures** (the proposal should repeat these):\n\n"
        + table(["Figure", "Counts", "Piece", "Quote"], rows)
    )


def _render_qualify(data: Json) -> str:
    out = [f"**Recommendation: {str(data.get('recommendation', '?')).replace('_', '-').upper()}**\n"]
    out += [f"- {r}" for r in data.get("reasons", [])]
    if data.get("library_is_test_data"):
        label = data.get("library_test_label") or "the fictional test library"
        out.append(f"\n> Built from **{label}**: this is not a real bid decision.")
    out.append("\n### Entry requirements\n")
    out.append(
        table(
            ["Id", "Requirement", "Verdict", "AI said", "Evidence", "Why"],
            [
                [c["entry_id"], c["requirement"], c["status"], c["ai_status"], "; ".join(c["evidence"])[:200], c["explanation"]]
                for c in data.get("checks", [])
            ],
        )
    )
    if data.get("risks"):
        out.append("\n### Risks\n")
        out += [f"- {r}" for r in data["risks"]]
    out.append("\n### Only people can supply\n")
    out.append(
        table(
            ["Item", "Why", "Owner", "Due"],
            [[h["item"], h["why"], h["owner_role"], h["due"]] for h in data.get("human_inputs", [])],
        )
    )
    return "\n".join(out) + "\n"


def _render_plan(data: Json) -> str:
    sections = data.get("sections", [])
    out = [
        f"Budget: **{data.get('total_budget_words', 0):,} words** ({data.get('budget_basis', '')}); "
        f"sections add up to {sum(s.get('budget_words', 0) for s in sections):,}.\n",
        f"Types of work found in the RFP: {', '.join(f'{k} ({v})' for k, v in data.get('work_types', {}).items()) or 'none'}. "
        f"Industry: {', '.join(data.get('industries', [])) or 'unknown'}.\n",
    ]
    # The outline not fitting the page limit is decided here, at the plan approval — show it first.
    out[1:1] = [f"> **⚠ {w}**\n" for w in data.get("warnings", []) if "may not fit" in w]
    if data.get("held_out"):
        out.append(f"Hidden from the writer: {', '.join(data['held_out'])}\n")
    out.append("### Sections\n")
    out.append(
        table(
            ["#", "Heading", "From", "RFP ref", "Kind", "How", "Words", "Requirements", "Picks"],
            [
                [
                    s["number"],
                    s["heading"],
                    s.get("origin", "rfp"),
                    s.get("rfp_ref", ""),
                    s["section_kind"],
                    s["mode"] + (" (written last)" if s.get("write_last") else ""),
                    s.get("budget_words", 0),
                    len(s.get("requirement_ids", [])),
                    ", ".join(s.get("project_ids", []) + s.get("person_ids", []) + s.get("method_ids", [])),
                ]
                for s in sections
            ],
        )
    )
    out.append("\n### Team\n")
    staff = data.get("staff", [])
    out.append(
        table(
            ["Id", "Name", "Role", "Hours", "Why"],
            [[a["person_id"], a["name"], a["role"], a["hours"], "; ".join(a.get("reasons", []))] for a in staff],
        )
    )
    out.append(f"Total: {sum(a['hours'] for a in staff):,} hours\n")
    out.append("\n### References (past projects)\n")
    out.append(
        table(
            ["Id", "Client", "Why"], [[p["project_id"], p["client"], "; ".join(p["reasons"])] for p in data.get("projects", [])]
        )
    )
    out.append("\n### Documents to submit\n")
    out.append(
        table(
            ["Requirement", "Kind", "What", "Sample report"],
            [[x["requirement_id"], x["kind"], x["what"], x.get("sample_report_id", "")] for x in data.get("package", [])],
        )
    )
    out.append("\n### Only people can supply\n")
    out.append(
        table(
            ["Item", "Why", "Owner", "Due"],
            [[h["item"], h["why"], h["owner_role"], h["due"]] for h in data.get("human_inputs", [])],
        )
    )
    if data.get("warnings"):
        out.append("\n### Warnings\n")
        out += [f"- {w}" for w in data["warnings"]]
    return "\n".join(out) + "\n"


def _render_outline(data: Json) -> str:
    d = data.get("design", {})
    secs = d.get("sections", [])
    parents = {x["id"]: x.get("parent_id", "") for x in secs}

    def depth(sid: str) -> int:
        n = 0
        while parents.get(sid):
            sid, n = parents[sid], n + 1
        return n

    out = [
        f"{len(secs)} sections: {sum(x['origin'] == 'rfp' for x in secs)} required by the RFP, "
        f"{sum(x['origin'] == 'house' for x in secs)} from the house template, "
        f"{sum(x['origin'] == 'added' for x in secs)} added.\n"
    ]
    out.append(
        table(
            ["Heading", "From", "Kind", "Requirements", "Q&A", "Purpose"],
            [
                [
                    "  " * depth(x["id"]) + x["heading"],
                    x["origin"] + (f" ({x['rfp_ref']})" if x.get("rfp_ref") else ""),
                    x["section_kind"],
                    ", ".join(x.get("requirement_ids", [])),
                    len(x.get("qa_ids", [])),
                    x.get("purpose", ""),
                ]
                for x in secs
            ],
        )
    )
    if d.get("notes"):
        out += ["\n**Choices**\n", *[f"- {n}" for n in d["notes"]]]
    if data.get("fixes"):
        out += ["\n**Repaired by code**\n", *[f"- {f}" for f in data["fixes"]]]
    return "\n".join(out) + "\n"


def _render_plan_review(data: Json) -> str:
    out = []
    out.append("**Outline changes**\n")
    out += [f"- {c}" for c in data.get("changes", [])] or ["- none"]
    if data.get("pointers"):
        out.append(f"\nSections that only point to another: {len(data['pointers'])}")
    out.append("\n**Team chosen by the reviewer**\n")
    out.append(table(["Id", "Role on this bid", "Why"], [[c["person_id"], c["role"], c["reason"]] for c in data.get("team", [])]))
    out.append("\n**Past projects chosen by the reviewer**\n")
    out.append(table(["Id", "Why"], [[c["project_id"], c["reason"]] for c in data.get("projects", [])]))
    if data.get("section_projects"):
        out.append("\n**Projects given to other sections as evidence**\n")
        out += [f"- {sid}: {', '.join(ids)}" for sid, ids in data["section_projects"].items()]
    if data.get("notes"):
        out += ["\n**Reviewer's notes**\n", *[f"- {n}" for n in data["notes"]]]
    if data.get("refused"):
        out += ["\n**Not applied (code's rules)**\n", *[f"- {r}" for r in data["refused"]]]
    return "\n".join(out) + "\n"


def _render_draft(data: Json) -> str:
    rows = [
        [
            d["key"],
            d["words"],
            d["budget_words"],
            d["attempts"],
            len(d["draft"].get("gaps", [])),
            ", ".join(d.get("unknown_placeholders", [])),
            "; ".join(d["draft"].get("commitments", []))[:120],
        ]
        for d in data.get("sections", [])
    ]
    return table(["Section", "Words", "Budget", "Attempts", "Gaps", "Unknown placeholders", "Commitments"], rows)


def _render_fill(data: Json) -> str:
    items = data.get("open_items", [])
    out = [
        f"{data.get('placeholders_filled', 0)} placeholders filled by code · total hours {data.get('total_hours', 0):,} · "
        f"{len(items)} item(s) left open\n"
    ]
    out.append(
        table(
            ["Needs", "Where", "Found by", "Owner"], [[i["needs"], i["where"], i["source"], i["owner_role"]] for i in items[:80]]
        )
    )
    return "\n".join(out) + "\n"


def _render_verify(data: Json) -> str:
    grades = data.get("grades", [])
    counts: dict[str, int] = {}
    for g in grades:
        counts[g["grade"]] = counts.get(g["grade"], 0) + 1
    out = [f"Reviewer grades: {', '.join(f'{k} {v}' for k, v in sorted(counts.items())) or 'none'}\n"]
    if data.get("rewritten_sections"):
        out.append(f"Rewritten once after review: {', '.join(data['rewritten_sections'])}\n")
    out.append("### Code checks\n")
    out.append(
        table(
            ["Status", "Check", "Value", "Target"],
            [[c["status"], c["label"], c.get("value"), c.get("target", "")] for c in data.get("checks", [])],
        )
    )
    out.append("\n### Section lengths\n")
    out.append(
        table(
            ["Section", "Words", "Budget", "Over"],
            [[x["section"], x["words"], x["budget"], x["over"]] for x in data.get("section_lengths", [])],
        )
    )
    issues = data.get("proposal_issues", [])
    if issues:
        out.append("\n### Whole-proposal review\n")
        out.append(
            table(
                ["Kind", "Sections", "Problem", "Fix", "Outcome"],
                [[i["kind"], ", ".join(i.get("sections", [])), i["problem"], i["fix"], i["outcome"]] for i in issues],
            )
        )
    out.append("\n### Requirement grades\n")
    out.append(
        table(
            ["Id", "Requirement", "Grade", "Why"],
            [[g["requirement_id"], g["requirement"], g["grade"], g["reason"]] for g in grades],
        )
    )
    return "\n".join(out) + "\n"


def _render_export(data: Json) -> str:
    return (
        f"Output folder: `{data.get('output_dir')}`\n\nFiles: {', '.join(data.get('files', []))}\n\n"
        f"Open items on the to-do list: **{data.get('open_items')}** · "
        f"scorecard of the finished file: {data.get('scorecard_counts')}\n"
    )


STAGE_RENDERERS: dict[str, tuple[str, Callable[[Json], str]]] = {
    "ingest": ("Reading the RFP files", _render_ingest),
    "solicitation_map": (
        "Solicitation map (Step 2) — for approval",
        lambda d: _render_solicitation_map(d) + _render_scope(d) + _render_map_review(d),
    ),
    "qualify": ("Should we apply? (Step 3)", _render_qualify),
    "outline": ("Outline (Step 4a)", _render_outline),
    "plan_review": ("Outline review, team and projects (Step 4b)", _render_plan_review),
    "plan": ("Plan (Step 4c) — for approval", _render_plan),
    "draft": ("Writing (Step 5)", _render_draft),
    "fill_facts": ("Facts filled in (Step 6)", _render_fill),
    "verify": ("Checks and review (Step 7)", _render_verify),
    "export": ("Output (Step 8)", _render_export),
}


# ── metrics ─────────────────────────────────────────────────────────────────────────────


def compute_metrics(run_dir: Path, events: list[Json] | None = None) -> dict[str, Any]:
    events = events if events is not None else _read_events(run_dir)
    try:
        run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = {}
    m: dict[str, Any] = {k: None for k in V1_METRIC_KEYS}
    calls = [e for e in events if e.get("event") == "llm-call"]
    warnings = [e for e in events if e.get("level") in ("warn", "error") and e.get("event") != "snapshot"]

    m.update(
        {
            "traceVersion": run.get("traceVersion"),
            "pipelineLabel": run.get("pipelineLabel"),
            "gitCommit": run.get("gitCommit"),
            "llm.calls": len(calls),
            "llm.errors": sum(1 for e in calls if e.get("error")),
            "llm.truncated": sum(1 for e in calls if e.get("truncated")),
            "llm.missingToolCall": 0 if calls else None,  # v2 uses structured outputs; no tool calls to miss
            "llm.inputTokens": sum(e.get("inputTokens") or 0 for e in calls),
            "llm.outputTokens": sum(e.get("outputTokens") or 0 for e in calls),
            "llm.estimatedCostUsd": round(sum(e.get("estimated_cost_usd") or 0 for e in calls), 4),
            "warnings.count": len(warnings),
            # v2-only metrics
            "llm.refused": sum(1 for e in calls if e.get("refused")),
            "llm.fallbackUsed": sum(1 for e in calls if e.get("fallbackUsed")),
        }
    )

    ingest = latest_snapshot(run_dir, events, "ingest")
    if ingest:
        docs = ingest.get("documents", [])
        nodes = [n for d in docs for n in d.get("nodes", [])]
        m["ingest.files"] = len(docs)
        m["ingest.unsupportedFiles"] = sum(1 for d in docs if d.get("status") == "unsupported")
        m["ingest.pieces"] = len(nodes)
        m["ingest.piecesWithRfpNumbering"] = sum(1 for n in nodes if n.get("ref"))
        m["ingest.characters"] = sum(len(n.get("text", "")) for n in nodes)
        m["ingest.failedFiles"] = sum(1 for d in docs if d.get("status") == "failed")
        m["ingest.partialFiles"] = sum(1 for d in docs if d.get("status") == "partial")
        m["ingest.headings"] = sum(1 for n in nodes if n.get("kind") == "heading")
        m["ingest.headingsWithRfpNumbering"] = sum(1 for n in nodes if n.get("kind") == "heading" and n.get("ref"))
        m["ingest.tables"] = sum(d.get("tables", 0) for d in docs)
        m["ingest.qaItems"] = sum(1 for n in nodes if n.get("kind") == "qa_item")
        m["ingest.formFields"] = sum(len(d.get("form_fields", [])) for d in docs)
        m["ingest.ocrNeededPages"] = sum(len(d.get("ocr_needed_pages", [])) for d in docs)
        m["ingest.readerWarnings"] = sum(len(d.get("warnings", [])) for d in docs)

    smap = latest_snapshot(run_dir, events, "solicitation_map")
    if smap:
        mp, ck = smap.get("map", {}), smap.get("checks", {})
        reqs = mp.get("requirements", [])
        quotes = ck.get("quotes", [])
        # v1-compatible names where the meaning matches (v1's plan step ≈ v2's outline).
        m["requirements.raw"] = len(reqs)
        m["requirements.kept"] = len(reqs)
        m["plan.sections"] = len(mp.get("outline", []))
        m["plan.unassignedRequirements"] = len(ck.get("narrative_unassigned", []))
        m["plan.unknownRequirementIds"] = len(ck.get("outline_unknown_requirement_ids", []))
        m["plan.pageLimitPages"] = mp.get("rules", {}).get("page_limit_pages")
        m["plan.conflictsFlagged"] = sum(1 for x in mp.get("later_changes", []) if not x.get("resolved"))
        # v2-only
        m["requirements.mandatory"] = sum(1 for r in reqs if r.get("mandatory"))
        m["requirements.quotesExact"] = sum(1 for q in quotes if q.get("status") == "ok")
        m["requirements.quotesInOtherPiece"] = sum(1 for q in quotes if q.get("status") == "in_other_piece")
        m["requirements.quotesNotFoundInSource"] = sum(1 for q in quotes if q.get("status") in ("not_found", "unknown_piece"))
        m["requirements.unknownRfpRefs"] = len(ck.get("unknown_rfp_refs", []))
        m["requirements.numberedItemsNotCited"] = len(ck.get("numbered_items_not_cited", []))
        m["map.entryRequirements"] = len(mp.get("entry_requirements", []))
        m["map.laterChanges"] = len(mp.get("later_changes", []))
        m["map.openQuestions"] = len(mp.get("open_questions", []))
        m["map.qaItemsCited"] = ck.get("qa_items_cited")
        m["map.deadlineWarning"] = bool(ck.get("deadline_warning"))
        m["map.scopeFacts"] = len(mp.get("scope_facts", []))

    memo = latest_snapshot(run_dir, events, "qualify")
    if memo:
        m["qualify.recommendation"] = memo.get("recommendation")
        m["qualify.notMet"] = sum(1 for c in memo.get("checks", []) if c.get("status") == "not_met")
        m["qualify.noProof"] = sum(1 for c in memo.get("checks", []) if c.get("status") == "no_proof")
    plan = latest_snapshot(run_dir, events, "plan")
    if plan:
        m["plan.budgetWords"] = plan.get("total_budget_words")
        m["plan.staffHours"] = sum(a.get("hours", 0) for a in plan.get("staff", []))
        m["plan.references"] = len(plan.get("projects", []))
    draft = latest_snapshot(run_dir, events, "draft")
    if draft:
        secs = draft.get("sections", [])
        m["draft.words"] = sum(d.get("words", 0) for d in secs)
        m["draft.sectionsShortened"] = sum(1 for d in secs if d.get("attempts", 1) > 1)
    verify = latest_snapshot(run_dir, events, "verify")
    if verify:
        grades = verify.get("grades", [])
        m["review.graded"] = len(grades)
        m["review.met"] = sum(1 for g in grades if g.get("grade") == "met")
        m["review.notMet"] = sum(1 for g in grades if g.get("grade") == "not_met")
        m["review.rewrittenSections"] = len(verify.get("rewritten_sections", []))
        m["checks.failed"] = sum(1 for c in verify.get("checks", []) if c.get("status") == "fail")
        m["todo.openItems"] = len(verify.get("open_items", []))
    return m


# ── report ──────────────────────────────────────────────────────────────────────────────


def build_report(run_dir: Path) -> tuple[str, dict[str, Any]]:
    events = _read_events(run_dir)
    metrics = compute_metrics(run_dir, events)
    try:
        run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = {}

    out: list[str] = [
        f"# Pipeline trace — {run.get('runId', run_dir.name)}\n",
        f"- Created: {run.get('createdAt', '?')} · Pipeline: **{run.get('pipelineLabel', '?')}**"
        f" · Git commit: `{run.get('gitCommit') or '?'}`",
        f"- Input: {run.get('input', '—')}",
        f"- Warnings/errors: **{metrics['warnings.count']}** (listed at the bottom)\n",
        "Full detail: `stages/` (output of each step), `llm-calls/` (exact prompts and answers), `events.jsonl` (timeline).",
    ]

    problems = [x for x in problems_from(events) if x.level != "retried"]
    retried = sum(1 for x in problems_from(events) if x.level == "retried")
    if problems or retried:
        out.append("\n## Problems during this run\n")
        out += [f"- {'⛔' if x.level == 'failed' else '⚠'} {x.text}" for x in problems]
        if retried:
            out.append(f"- ↻ {retried} AI call(s) failed for a temporary reason and were retried (details under Warnings).")

    snaps = [e for e in events if e.get("event") == "snapshot"]
    out.append("\n## Steps run\n")
    out.append(
        table(
            ["When", "Step", "Summary"],
            [
                [e["ts"], e["stage"], {k: v for k, v in e.items() if k not in ("ts", "stage", "event", "level", "file")}]
                for e in snaps
            ],
        )
    )
    skipped = [e for e in events if e.get("event") == "not-built-yet"]
    if skipped:
        out.append("Steps not built yet (the run stopped before them): " + ", ".join(e["stage"] for e in skipped) + "\n")

    for stage, (title, render) in STAGE_RENDERERS.items():
        data = latest_snapshot(run_dir, events, stage)
        if data is not None:
            out.append(f"\n## {title}\n")
            out.append(render(data))

    calls = [e for e in events if e.get("event") == "llm-call"]
    out.append("\n## Claude calls\n")
    out.append(f"Estimated cost of this run: **${metrics['llm.estimatedCostUsd']:.2f}** (prices in config/pipeline.yaml)\n")
    out.append(
        table(
            ["Step", "Model", "Stop reason", "Tokens in/out", "Est. $", "Seconds", "Fallback", "Error"],
            [
                [
                    e["stage"],
                    e.get("model"),
                    e.get("stopReason"),
                    f"{e.get('inputTokens')}/{e.get('outputTokens')}",
                    e.get("estimated_cost_usd"),
                    round((e.get("ms") or 0) / 1000, 1),
                    e.get("fallbackUsed"),
                    e.get("error"),
                ]
                for e in calls
            ],
        )
    )

    warnings = [e for e in events if e.get("level") in ("warn", "error") and e.get("event") != "snapshot"]
    out.append("\n## Warnings and errors\n")
    out.append(
        table(
            ["When", "Step", "Event", "Level", "Details"],
            [
                [
                    e["ts"],
                    e["stage"],
                    e["event"],
                    e["level"],
                    {k: v for k, v in e.items() if k not in ("ts", "stage", "event", "level")},
                ]
                for e in warnings
            ],
        )
    )

    out.append("\n## Metrics\n")
    out.append(table(["Metric", "Value"], [[k, v] for k, v in metrics.items()]))
    return "\n".join(out) + "\n", metrics


def write_report(run_dir: Path) -> None:
    if not run_dir.exists():
        return
    markdown, metrics = build_report(run_dir)
    (run_dir / "REPORT.md").write_text(markdown, encoding="utf-8")
    (run_dir / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")


def load_metrics(path_or_run: Path) -> dict[str, Any]:
    """Accepts a run folder or a metrics.json path — works for v1 and v2 traces alike."""
    p = path_or_run / "metrics.json" if path_or_run.is_dir() else path_or_run
    return json.loads(p.read_text(encoding="utf-8"))
