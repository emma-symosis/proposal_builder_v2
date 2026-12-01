"""Reader survey: run the Step 1 readers over every file under a folder tree and summarise.

Used to check the readers against many real RFPs at once — no AI calls, nothing sent
anywhere. Each file gets one row: did it read, how much text, how much of it kept the RFP's
numbering, tables, Q&A pairs, form fields, warnings and time taken. A reader crash on one
file is recorded in its row and the survey carries on.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from proposal_builder.models.rfp import RfpDocument
from proposal_builder.pipeline.stages.ingest import IngestStage

READABLE = {".docx", ".pdf", ".txt", ".md"}
LISTED = READABLE | {".doc", ".xlsx", ".xls"}


@dataclass
class SurveyRow:
    folder: str
    doc: RfpDocument
    seconds: float

    @property
    def numbered_pct(self) -> int | None:
        n = len(self.doc.nodes)
        return round(100 * sum(1 for x in self.doc.nodes if x.ref) / n) if n else None


def survey(root: Path) -> list[SurveyRow]:
    reader = IngestStage()
    rows: list[SurveyRow] = []
    files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in LISTED and not p.name.startswith((".", "~$"))
    )
    for i, path in enumerate(files, start=1):
        started = time.monotonic()
        doc = reader._read(f"S{i}", path)  # noqa: SLF001 — same reader the pipeline uses
        rows.append(SurveyRow(folder=str(path.parent.relative_to(root)), doc=doc, seconds=round(time.monotonic() - started, 2)))
    return rows


def survey_markdown(root: Path, rows: list[SurveyRow]) -> str:
    def cell(v: object) -> str:
        return "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")

    by_status: dict[str, int] = {}
    for r in rows:
        by_status[r.doc.status] = by_status.get(r.doc.status, 0) + 1
    qa_total = sum(1 for r in rows for n in r.doc.nodes if n.kind == "qa_item")
    scanned_total = sum(len(r.doc.ocr_needed_pages) for r in rows)
    lines = [
        f"# Reader survey — {root}\n",
        f"{len(rows)} files · " + " · ".join(f"{k}: {v}" for k, v in sorted(by_status.items())),
        f"· tables: {sum(r.doc.tables for r in rows)} · Q&A pairs: {qa_total}"
        f" · form fields: {sum(len(r.doc.form_fields) for r in rows)} · scanned pages: {scanned_total}\n",
        "| Folder | File | Status | Pages | Pieces | Numbered | Tables | Q&A | Fields | Warnings | Secs | Message |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        d = r.doc
        lines.append(
            "| "
            + " | ".join(
                cell(v)
                for v in [
                    r.folder,
                    d.filename,
                    d.status,
                    d.pages,
                    len(d.nodes),
                    f"{r.numbered_pct}%" if r.numbered_pct is not None else "",
                    d.tables,
                    sum(1 for n in d.nodes if n.kind == "qa_item"),
                    len(d.form_fields),
                    len(d.warnings),
                    r.seconds,
                    d.message,
                ]
            )
            + " |"
        )
    warned = [r for r in rows if r.doc.warnings]
    if warned:
        lines.append("\n## Warnings\n")
        for r in warned:
            for w in r.doc.warnings:
                lines.append(f"- `{r.folder}/{r.doc.filename}`: {w}")
    return "\n".join(lines) + "\n"
