"""Step 8 — two outputs: the client's proposal and the team's to-do list.

- `proposal.docx` (plus `proposal.pdf` and `proposal.md`): the RFP's numbering and headings as real Word
  headings, a table of contents that Word fills in on opening, tables, and the
  requirements checklist as an appendix. Remaining `[NEEDS: …]` markers are highlighted so
  nobody can miss them — they are the people's 20%.
- `TODO.md` (and `todo.json`): team only. Every open item grouped by who owns it, with due
  dates — decisions, prices, signatures, missing facts, weak answers, failed checks — and
  the list of documents to submit with the proposal.
- `scorecard/`: the finished Word file graded by the same scorecard used on human
  proposals, read back from disk.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import cast

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from docx.styles.style import ParagraphStyle

from proposal_builder.models.proposal import Block, ExportResult, OpenItem, Plan, VerifyResult
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.figures import numbered
from proposal_builder.pipeline.stages.export_pdf import write_pdf
from proposal_builder.pipeline.stages.verify import client_names, scope_numbers_from_map
from proposal_builder.scorecard import card as sc
from proposal_builder.scorecard.models import load_rules

NEEDS = re.compile(r"(\[NEEDS:[^\]]*\])")
OWNER_TITLES = {
    "bid_decision": "Bid decision",
    "pricing": "Pricing",
    "signatory": "Signatures and forms",
    "finance": "Finance",
    "references": "References",
    "staffing": "Staffing",
    "legal": "Legal",
    "content": "Proposal content",
    "other": "Other",
}


# ── Word ─────────────────────────────────────────────────────────────────────────────────


def _runs(paragraph, text: str) -> None:  # noqa: ANN001
    for part in NEEDS.split(text):
        if not part:
            continue
        run = paragraph.add_run(part)
        if NEEDS.fullmatch(part):
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
            run.bold = True


def _table(doc, rows: list[list[str]]) -> None:  # noqa: ANN001
    if not rows:
        return
    width = max(len(r) for r in rows)
    t = doc.add_table(rows=len(rows), cols=width)
    t.style = "Table Grid"
    for i, r in enumerate(rows):
        for j in range(width):
            cell = t.cell(i, j)
            cell.paragraphs[0].text = ""
            _runs(cell.paragraphs[0], r[j] if j < len(r) else "")
            if i == 0:
                for run in cell.paragraphs[0].runs:
                    run.bold = True
    doc.add_paragraph()


def _toc(doc) -> None:  # noqa: ANN001
    """A real Word table of contents; `updateFields` makes Word fill in page numbers on opening."""
    p = doc.add_paragraph()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    begin.set(qn("w:dirty"), "true")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = 'TOC \\o "1-2" \\h \\z \\u'
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    for el in (begin, instr, sep):
        r = p.add_run()
        r._r.append(el)  # noqa: SLF001
    p.add_run("Contents")
    r = p.add_run()
    r._r.append(end)  # noqa: SLF001
    settings = doc.settings.element
    upd = OxmlElement("w:updateFields")
    upd.set(qn("w:val"), "true")
    settings.append(upd)


def _blocks(doc, blocks: list[Block], level: int) -> None:  # noqa: ANN001
    for b in blocks:
        if b.kind == "subheading":
            doc.add_heading(b.text, level=min(level + 1, 4))
        elif b.kind == "bullets":
            for item in b.items:
                _runs(doc.add_paragraph(style="List Bullet"), item)
        elif b.kind == "table":
            _table(doc, b.rows)
        elif b.text:
            _runs(doc.add_paragraph(), b.text)


def write_docx(
    path: Path,
    *,
    smap: SolicitationMap,
    plan: Plan,
    verify: VerifyResult,
    company: str,
    test_data: bool,
    test_label: str = "the fictional test library",
) -> None:
    doc = Document()
    normal = cast(ParagraphStyle, doc.styles["Normal"])
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    header = doc.sections[0].header.paragraphs[0]
    header.text = " | ".join(x for x in [company, smap.client_name, smap.solicitation_number] if x)
    if test_data:
        header.text += f" | TEST OUTPUT — {test_label}"

    doc.add_paragraph(smap.solicitation_title or "Proposal", style="Title")
    for line in [
        f"Response to {smap.solicitation_number}" if smap.solicitation_number else "",
        f"Prepared for {smap.client_name}" if smap.client_name else "",
        f"Prepared by {company}",
        date.today().strftime("%B %-d, %Y"),
    ]:
        if line:
            doc.add_paragraph(line)
    if test_data:
        _runs(doc.add_paragraph(), f"[NEEDS: TEST OUTPUT built from {test_label} — not for submission]")
    doc.add_page_break()

    filled = {s.key: s for s in verify.proposal.sections}
    figures = numbered(plan, verify.proposal.figures)
    for s in plan.sections:
        doc.add_heading(f"{s.number} {s.heading}".strip(), level=min(s.level, 3))
        if s.mode == "toc":
            _toc(doc)
        elif s.key in filled:  # the matrix section holds its grouped tables (Step 7)
            _blocks(doc, filled[s.key].blocks, s.level)
        for n, f in figures.get(s.key, []):
            image = path.parent / f.file
            if image.exists():
                doc.add_picture(str(image), width=Inches(6.5))
                caption = doc.add_paragraph()
                run = caption.add_run(f"Figure {n}. {f.title}")
                run.italic = True
                run.font.size = Pt(9)
    doc.save(str(path))


def write_markdown(plan: Plan, verify: VerifyResult) -> str:
    filled = {s.key: s for s in verify.proposal.sections}
    figures = numbered(plan, verify.proposal.figures)
    out: list[str] = []
    for s in plan.sections:
        out.append(f"\n{'#' * min(s.level, 4)} {s.number} {s.heading}\n")
        after = [f"\n![Figure {n}. {f.title}]({f.file})\n\n*Figure {n}. {f.title}*\n" for n, f in figures.get(s.key, [])]
        blocks = filled[s.key].blocks if s.key in filled else []
        for b in blocks:
            if b.kind == "subheading":
                out.append(f"\n{'#' * min(s.level + 1, 5)} {b.text}\n")
            elif b.kind == "bullets":
                out += [f"- {i}" for i in b.items]
            elif b.kind == "table" and b.rows:
                # A blank line before and after, or two tables in a row read as one.
                w = max(len(r) for r in b.rows)
                out.append("")
                out.append("| " + " | ".join(b.rows[0] + [""] * (w - len(b.rows[0]))) + " |")
                out.append("|" + "---|" * w)
                out += ["| " + " | ".join(r + [""] * (w - len(r))) + " |" for r in b.rows[1:]]
                out.append("")
            elif b.text:
                out.append(f"\n{b.text}\n")
        out += after
    return "\n".join(out).strip() + "\n"


# ── To-do list ───────────────────────────────────────────────────────────────────────────


def todo_markdown(ctx: PipelineContext, smap: SolicitationMap, plan: Plan, verify: VerifyResult, items: list[OpenItem]) -> str:
    memo = ctx.outputs.get("qualify")
    lib = ctx.library
    out = [
        f"# To-do: {smap.client_name} {smap.solicitation_number}".rstrip(),
        "",
        "*Team only. Never send this file to the client.*",
        "",
    ]
    if lib.is_test_data:
        detail = (
            "Names, projects and figures are not real."
            if not lib.test_reason
            else "Cards are real but unchecked: verify every fact before anything is submitted."
        )
        out += [f"> **TEST OUTPUT.** Built from {lib.test_label}. {detail}", ""]
    if smap.rules.deadline:
        out += [f"**Deadline:** {smap.rules.deadline}", ""]
    if memo:
        out += [f"**Bid recommendation:** {memo.recommendation.replace('_', '-').upper()}", *[f"- {r}" for r in memo.reasons], ""]
    by_owner: dict[str, list[OpenItem]] = {}
    for i in items:
        by_owner.setdefault(i.owner_role, []).append(i)
    out.append(f"## Open items ({len(items)})\n")
    for role in OWNER_TITLES:
        group = by_owner.get(role, [])
        if not group:
            continue
        out.append(f"### {OWNER_TITLES[role]} ({len(group)})\n")
        out += ["| Needs | Where | Due | Found by |", "|---|---|---|---|"]
        out += [f"| {i.needs.replace('|', '/')} | {i.where.replace('|', '/')} | {i.due or '—'} | {i.source} |" for i in group]
        out.append("")
    out.append("## Documents to submit with the proposal\n")
    reports = {r.id: r for r in lib.sample_reports}
    out += ["| Requirement | What | Suggested file |", "|---|---|---|"]
    for p in plan.package:
        sugg = reports[p.sample_report_id].title if p.sample_report_id in reports else "—"
        out.append(f"| {p.requirement_id} | {p.what} | {sugg} |")
    out.append("\n## Requirements checklist (internal status)\n")
    out += ["| Id | RFP ref | Requirement | Where | Status |", "|---|---|---|---|---|"]
    out += [f"| {m.requirement_id} | {m.rfp_ref} | {m.requirement} | {m.location} | {m.status} |" for m in verify.matrix]
    if plan.warnings:
        out += ["\n## Plan warnings\n", *[f"- {w}" for w in plan.warnings]]
    if verify.rewritten_sections:
        out += ["\n## Sections rewritten after review\n", *[f"- {s}" for s in verify.rewritten_sections]]
    return "\n".join(out) + "\n"


class ExportStage:
    name = "export"
    title = "Client proposal (Word + PDF) + team to-do list"
    output_model = ExportResult

    def run(self, ctx: PipelineContext) -> ExportResult:
        smap: SolicitationMap = ctx.outputs["solicitation_map"].map
        plan: Plan = ctx.outputs["plan"]
        verify: VerifyResult = ctx.outputs["verify"]
        out = ctx.output_dir
        out.mkdir(parents=True, exist_ok=True)
        company = str(ctx.config.facts.company.get("legal_name").value if ctx.config.facts.company.get("legal_name") else "")  # type: ignore[union-attr]
        test = ctx.library.is_test_data

        docx_path = out / "proposal.docx"
        label = ctx.library.test_label
        write_docx(docx_path, smap=smap, plan=plan, verify=verify, company=company, test_data=test, test_label=label)
        write_pdf(out / "proposal.pdf", smap=smap, plan=plan, verify=verify, company=company, test_data=test, test_label=label)
        (out / "proposal.md").write_text(write_markdown(plan, verify), encoding="utf-8")

        # Dedupe the to-do list (the same missing fact can surface in several places).
        seen: set[tuple[str, str]] = set()
        items: list[OpenItem] = []
        for i in verify.open_items:
            k = (i.needs, i.where)
            if k not in seen:
                seen.add(k)
                items.append(i)
        (out / "TODO.md").write_text(todo_markdown(ctx, smap, plan, verify, items), encoding="utf-8")
        (out / "todo.json").write_text(json.dumps([i.model_dump() for i in items], indent=2), encoding="utf-8")

        card = sc.build_scorecard(
            docx_path,
            label=f"v2-{ctx.run_id}",
            rules=load_rules(ctx.settings.config_dir),
            config=ctx.config,
            smap=smap,
            ingest=ctx.outputs.get("ingest"),
            client_names=client_names(smap),
            scope_numbers=scope_numbers_from_map(smap),
            inputs_note={"run_id": ctx.run_id, "library": ctx.library.source},
        )
        sc.save(card, out / "scorecard")

        files = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
        result = ExportResult(output_dir=str(out), files=files, open_items=len(items), scorecard_counts=card.counts())
        trace_stage(self.name, result, open_items=len(items), **{f"scorecard_{k}": v for k, v in card.counts().items()})
        if test:
            trace_event(self.name, "test-output", level="warn", message=f"Proposal built from {label}.")
        return result
