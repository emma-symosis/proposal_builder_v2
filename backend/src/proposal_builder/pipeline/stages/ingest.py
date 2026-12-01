"""Step 1 — read the RFP files into numbered, located pieces.

Each file goes to the reader for its type (Word, PDF, plain text). Every file appears in
the result — read, partly read, failed or unsupported, with the reason — and nothing is
silently skipped or cut off. A reader that crashes on one file marks that file as failed
and the run carries on with the others.

Files are then put in "newest wins" order: base RFP → attachments/forms → addenda (by
number) → Q&A (by date), so in Step 2 a later document's change to a fact overrides the
earlier one.
"""

from __future__ import annotations

import contextlib
import re
from datetime import datetime
from pathlib import Path

from proposal_builder.models.rfp import DocumentRole, FileType, IngestResult, RfpDocument
from proposal_builder.observability.trace import trace_event, trace_stage
from proposal_builder.pipeline.base import PipelineContext
from proposal_builder.pipeline.readers.common import convert_qa_numbered, convert_qa_text
from proposal_builder.pipeline.readers.docx_reader import read_docx
from proposal_builder.pipeline.readers.pdf_reader import read_pdf
from proposal_builder.pipeline.readers.text_reader import read_text, read_text_nodes

__all__ = ["IngestStage", "guess_role", "read_text_nodes"]

_ROLE_PATTERNS: list[tuple[DocumentRole, re.Pattern[str]]] = [
    ("addendum", re.compile(r"addend|amendment|\badd\.?\s*\d", re.I)),
    # "Public Question & Answer-2.PDF" (Iowa State) once fell through to base RFP.
    ("qa", re.compile(r"q\s*&\s*a|\bquestions?\b|\banswers?\b|clarification|\bfaq\b", re.I)),
    ("form", re.compile(r"\bform(?![a-z])|affidavit|certification|signature|price\s*sheet|bid\s*reply", re.I)),
    ("attachment", re.compile(r"attachment|exhibit|appendix|sample", re.I)),
]
_ROLE_ORDER: dict[DocumentRole, int] = {"base_rfp": 0, "attachment": 1, "unknown": 1, "form": 2, "addendum": 3, "qa": 4}

_ADDENDUM_NO = re.compile(r"(?:addend(?:um|a)|amendment)\s*(?:no\.?|number|#)?\s*(\d{1,3})", re.I)
_NUMERIC_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_WORD_DATE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})\b", re.I)
_SUFFIX_TYPES: dict[str, FileType] = {
    ".docx": "docx",
    ".pdf": "pdf",
    ".txt": "txt",
    ".md": "md",
    ".doc": "doc",
    ".xlsx": "xlsx",
    ".xls": "xlsx",
}


def guess_role(filename: str) -> DocumentRole:
    for role, pattern in _ROLE_PATTERNS:
        if pattern.search(filename):
            return role
    return "base_rfp"


def parse_date(text: str) -> str | None:
    """First recognisable date in the text ("11/2/2026", "November 30, 2026"), as YYYY-MM-DD."""
    found: list[tuple[int, str]] = []
    m = _NUMERIC_DATE.search(text)
    if m:
        with contextlib.suppress(ValueError):  # e.g. 13/45/2026 is not a date
            found.append((m.start(), datetime(int(m.group(3)), int(m.group(1)), int(m.group(2))).date().isoformat()))
    m = _WORD_DATE.search(text)
    if m:
        try:
            parsed = datetime.strptime(f"{m.group(1)[:3]} {m.group(2)} {m.group(3)}", "%b %d %Y")
            found.append((m.start(), parsed.date().isoformat()))
        except ValueError:
            pass
    return min(found)[1] if found else None


def addendum_info(doc: RfpDocument) -> tuple[int | None, str | None]:
    """Addendum number and "as of" date.

    - Addendum: the date printed at the top (its issue date), else the filename's date.
    - Q&A log: the LATEST date it contains — the export date in the filename or the newest
      question/answer — because a running log is current as of its last entry, and that is
      what decides "newest wins" against the addenda.
    """
    head = " ".join(n.text for n in doc.nodes[:6])
    m = _ADDENDUM_NO.search(doc.filename) or _ADDENDUM_NO.search(head)
    number = int(m.group(1)) if m else None
    from_name = parse_date(doc.filename.replace("_", " "))
    if doc.role == "qa":
        dates = [d for d in [from_name, *(parse_date(n.qa.date) for n in doc.nodes if n.qa and n.qa.date)] if d]
        return number, max(dates) if dates else parse_date(head)
    return number, parse_date(head) or from_name


def read_text_qa(doc: RfpDocument) -> bool:
    """Turns a Q&A log written as running text into question/answer pieces, in place.
    True when the document is mainly such a log (so it is treated as the Q&A file)."""
    if doc.status not in ("complete", "partial") or any(n.kind == "qa_item" for n in doc.nodes):
        return False
    before = doc.char_count
    nodes = convert_qa_text(doc.doc_id, doc.nodes)
    if nodes is None:
        return False
    doc.nodes = nodes
    items = [n for n in nodes if n.kind == "qa_item"]
    doc.warnings.append(f"Read {len(items)} question/answer pair(s) written as text.")
    return sum(len(n.text) for n in items) > 0.5 * max(before, 1)


def read_numbered_qa(doc: RfpDocument) -> None:
    """For a file already known to be Q&A that has no pieces read as questions yet: reads
    numbered questions ("18. May the contractor…?") followed by their answers, in place."""
    if doc.status not in ("complete", "partial") or any(n.kind == "qa_item" for n in doc.nodes):
        return
    nodes = convert_qa_numbered(doc.doc_id, doc.nodes)
    if nodes is None:
        doc.warnings.append("A Q&A file, but no questions and answers could be picked out; read as plain text.")
        return
    doc.nodes = nodes
    doc.warnings.append(f"Read {sum(1 for n in nodes if n.kind == 'qa_item')} numbered question/answer pair(s).")


class IngestStage:
    output_model = IngestResult
    name = "ingest"
    title = "Read the RFP files"

    def run(self, ctx: PipelineContext) -> IngestResult:
        files = sorted(p for p in ctx.input_dir.iterdir() if p.is_file() and not p.name.startswith((".", "~$")))
        docs = [self._read(f"D{i}", path) for i, path in enumerate(files, start=1)]

        for d in docs:
            d.role = guess_role(d.filename)
            if read_text_qa(d) and d.role != "addendum":
                d.role = "qa"
            if d.role == "qa":
                read_numbered_qa(d)
            if d.role in ("addendum", "qa"):
                d.addendum_number, d.issued_date = addendum_info(d)

        # Newest wins: base → attachments/forms → addenda by number → Q&A by date.
        docs.sort(key=lambda d: (_ROLE_ORDER[d.role], d.addendum_number or 0, d.issued_date or "", d.filename))
        for order, d in enumerate(docs):
            d.order = order

        for d in docs:
            if d.status in ("unsupported", "failed"):
                trace_event(
                    self.name,
                    "file-not-read",
                    level="warn" if d.status == "unsupported" else "error",
                    filename=d.filename,
                    reason=d.message,
                )
            elif d.status == "partial":
                trace_event(self.name, "file-partly-read", level="warn", filename=d.filename, reason=d.message)
            if d.warnings:
                trace_event(self.name, "reader-warnings", level="warn", filename=d.filename, warnings=d.warnings)
        if not any(d.status in ("complete", "partial") for d in docs):
            trace_event(self.name, "no-readable-files", level="error", files=[d.filename for d in docs])

        result = IngestResult(documents=docs)
        nodes = [n for d in docs for n in d.nodes]
        trace_stage(
            self.name,
            result,
            files=len(docs),
            read=sum(1 for d in docs if d.status == "complete"),
            not_read=sum(1 for d in docs if d.status in ("unsupported", "failed")),
            pieces=len(nodes),
            numbered=sum(1 for n in nodes if n.ref),
            tables=sum(d.tables for d in docs),
            qa_items=sum(1 for n in nodes if n.kind == "qa_item"),
            characters=result.total_chars,
        )
        return result

    def _read(self, doc_id: str, path: Path) -> RfpDocument:
        suffix = path.suffix.lower()
        file_type: FileType = _SUFFIX_TYPES.get(suffix, "unsupported")
        try:
            if suffix == ".docx":
                return read_docx(path, doc_id)
            if suffix == ".pdf":
                return read_pdf(path, doc_id)
            if suffix in (".txt", ".md"):
                return read_text(path, doc_id, file_type)
        except Exception as exc:  # noqa: BLE001 — one bad file must not stop the run
            return RfpDocument(
                doc_id=doc_id,
                filename=path.name,
                file_type=file_type,
                status="failed",
                message=f"Reader error: {type(exc).__name__}: {exc}",
            )
        if suffix == ".doc":
            msg = "Old Word format (.doc) — open it in Word and save as .docx, then upload again."
        elif suffix in (".xlsx", ".xls"):
            msg = "Excel files are not read yet (planned). Check this file by hand."
        else:
            msg = f"File type {suffix or '(none)'} is not supported."
        return RfpDocument(doc_id=doc_id, filename=path.name, file_type=file_type, status="unsupported", message=msg)
