"""PDF reader that keeps structure, built on pdfplumber (MIT licence).

PDFs have no paragraphs, headings or list numbering — only words at positions on a page.
This reader rebuilds structure from that:

- lines from word positions; paragraphs from line spacing; words hyphenated across lines rejoined;
- page headers/footers (text repeated at the same place on most pages) removed from the body
  and kept separately;
- headings recognised by font size / bold, and numbering typed into the text ("4.2", "A.");
- tables kept as rows of cells — a clarifications table becomes question/answer pairs;
- unreadable symbols like "(cid:11)" and icon-font characters removed (and counted);
- fillable form fields listed by name;
- pages with almost no text but a large image flagged as needing OCR (not built yet), never
  silently treated as empty.

Known limitation: two-column page layouts are read left-to-right across both columns.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdfplumber

from proposal_builder.models.rfp import FormField, RfpDocument
from proposal_builder.pipeline.readers.common import (
    NodeSink,
    clean_text,
    convert_qa_tables,
    is_typed_bullet,
    parse_typed_number,
)

MARGIN_FRACTION = 0.09  # top/bottom band where page headers/footers live
REPEAT_FRACTION = 0.5  # appears on at least half the pages → header/footer
OCR_MAX_CHARS = 40  # a page with less text than this…
OCR_MIN_IMAGE_AREA = 0.4  # …and an image covering this much of the page → needs OCR
_PAGE_NUMBER = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.I)


@dataclass
class _Line:
    text: str
    top: float
    bottom: float
    x0: float
    size: float
    bold: bool
    page: int


def _signature(text: str) -> str:
    """Header/footer fingerprint: digits replaced so 'Page 3 of 10' matches 'Page 4 of 10'."""
    return re.sub(r"\d+", "#", " ".join(text.lower().split()))


def _words_to_lines(words: list[dict[str, Any]], page_no: int, tolerance: float = 3.0) -> list[_Line]:
    rows: list[list[dict[str, Any]]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if rows and abs(rows[-1][0]["top"] - w["top"]) <= tolerance:
            rows[-1].append(w)
        else:
            rows.append([w])
    lines: list[_Line] = []
    for row in rows:
        row.sort(key=lambda w: w["x0"])
        sizes = [float(w.get("size") or 0) for w in row]
        bold_chars = sum(len(w["text"]) for w in row if "bold" in str(w.get("fontname", "")).lower())
        total_chars = sum(len(w["text"]) for w in row) or 1
        lines.append(
            _Line(
                text=" ".join(w["text"] for w in row),
                top=min(w["top"] for w in row),
                bottom=max(w["bottom"] for w in row),
                x0=row[0]["x0"],
                size=max(sizes) if sizes else 0.0,
                bold=bold_chars / total_chars > 0.6,
                page=page_no,
            )
        )
    return lines


def _inside(word: dict[str, Any], bbox: tuple[float, float, float, float]) -> bool:
    x0, top, x1, bottom = bbox
    cx, cy = (word["x0"] + word["x1"]) / 2, (word["top"] + word["bottom"]) / 2
    return x0 <= cx <= x1 and top <= cy <= bottom


def _form_fields(pdf: Any) -> list[FormField]:
    out: list[FormField] = []
    for i, page in enumerate(pdf.pages, start=1):
        for annot in page.annots or []:
            data = annot.get("data") or {}
            subtype = str(data.get("Subtype", ""))
            if "Widget" not in subtype:
                continue
            name = data.get("T")
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            ft = data.get("FT")
            out.append(
                FormField(
                    name=str(name or f"(unnamed field on page {i})"),
                    field_type=str(ft).strip("/'") if ft is not None else None,
                    page=i,
                )
            )
    return out


def read_pdf_plain(path: Path, doc_id: str, reason: str) -> RfpDocument:
    """Fallback for PDFs the layout reader can't parse (malformed files): plain text page by
    page via pdfium. Paragraph numbering is still detected, but tables, headings and page
    headers/footers are not — so the file is marked 'partial', with the reason."""
    import pypdfium2 as pdfium

    sink = NodeSink(doc_id)
    pdf = pdfium.PdfDocument(str(path))
    try:
        n_pages = len(pdf)
        for i in range(n_pages):
            page = pdf[i]
            text = page.get_textpage().get_text_range().replace("\r\n", "\n").replace("\r", "\n")
            para: list[str] = []
            for line in [*text.split("\n"), ""]:
                line = line.strip()
                # New piece at a blank line, a numbered/bulleted line, or after a line that ends a sentence.
                starts_item = bool(line) and (parse_typed_number(line) is not None or is_typed_bullet(line))
                if para and (not line or starts_item or para[-1].endswith((".", ":", ";"))):
                    sink.add_typed(" ".join(para), page=i + 1)
                    para = []
                if line:
                    para.append(line)
    finally:
        pdf.close()
    warnings = [
        f"Read without layout because the PDF could not be parsed normally ({reason}). "
        "Tables, headings and page headers/footers were not detected.",
        *sink.finish(),
    ]
    return RfpDocument(
        doc_id=doc_id,
        filename=path.name,
        file_type="pdf",
        pages=n_pages,
        status="partial" if sink.nodes else "failed",
        message="Read as plain text only (malformed PDF)." if sink.nodes else f"Could not read PDF: {reason}",
        nodes=sink.nodes,
        warnings=warnings,
    )


def read_pdf(path: Path, doc_id: str) -> RfpDocument:
    try:
        return _read_pdf_layout(path, doc_id)
    except Exception as exc:  # noqa: BLE001 — malformed PDFs: fall back to plain text
        reason = f"{type(exc).__name__}: {str(exc)[:120]}"
        try:
            return read_pdf_plain(path, doc_id, reason)
        except Exception as exc2:  # noqa: BLE001
            return RfpDocument(
                doc_id=doc_id,
                filename=path.name,
                file_type="pdf",
                status="failed",
                message=f"Could not read PDF: {reason}; plain-text fallback also failed: {exc2}",
            )


def _read_pdf_layout(path: Path, doc_id: str) -> RfpDocument:
    base = {"doc_id": doc_id, "filename": path.name, "file_type": "pdf"}
    pdf = pdfplumber.open(path)

    sink = NodeSink(doc_id)
    with pdf:
        n_pages = len(pdf.pages)
        page_lines: list[list[_Line]] = []
        page_tables: list[list[tuple[float, list[list[str]]]]] = []
        ocr_pages: list[int] = []

        for page_no, page in enumerate(pdf.pages, start=1):
            tables = page.find_tables()
            bboxes = [t.bbox for t in tables]
            words = page.extract_words(extra_attrs=["size", "fontname"], keep_blank_chars=False)
            body_words = [w for w in words if not any(_inside(w, b) for b in bboxes)]
            page_lines.append(_words_to_lines(body_words, page_no))
            extracted: list[tuple[float, list[list[str]]]] = []
            for t in tables:
                rows = [[(c or "") for c in row] for row in t.extract()]
                extracted.append((t.bbox[1], rows))
            page_tables.append(extracted)

            text_chars = sum(len(w["text"]) for w in words)
            page_area = float(page.width * page.height) or 1.0
            image_area = sum(float(im["width"]) * float(im["height"]) for im in page.images)
            if text_chars < OCR_MAX_CHARS and image_area / page_area >= OCR_MIN_IMAGE_AREA:
                ocr_pages.append(page_no)

        # Header/footer detection across pages.
        headers_footers: list[str] = []
        repeated: set[str] = set()
        if n_pages >= 2:
            counts: Counter[str] = Counter()
            for lines, page in zip(page_lines, pdf.pages, strict=True):
                h = float(page.height)
                seen = {
                    _signature(ln.text) for ln in lines if ln.top < h * MARGIN_FRACTION or ln.bottom > h * (1 - MARGIN_FRACTION)
                }
                counts.update(seen)
            repeated = {sig for sig, c in counts.items() if c >= max(2, n_pages * REPEAT_FRACTION)}

        all_body: list[_Line] = []
        for lines, page in zip(page_lines, pdf.pages, strict=True):
            h = float(page.height)
            for ln in lines:
                in_margin = ln.top < h * MARGIN_FRACTION or ln.bottom > h * (1 - MARGIN_FRACTION)
                if in_margin and (_signature(ln.text) in repeated or _PAGE_NUMBER.match(ln.text.strip())):
                    cleaned = clean_text(ln.text)[0]
                    if cleaned and cleaned not in headers_footers:
                        headers_footers.append(cleaned)
                    continue
                all_body.append(ln)

        sizes = [ln.size for ln in all_body for _ in range(max(1, len(ln.text) // 10)) if ln.size]
        body_size = statistics.median(sizes) if sizes else 0.0
        heading_sizes = sorted({round(ln.size, 1) for ln in all_body if ln.size >= body_size + 1.5}, reverse=True)

        def heading_depth(ln: _Line) -> int | None:
            text = ln.text.strip()
            if len(text) > 120 or text.endswith((".", ",", ";")) and not parse_typed_number(text):
                return None
            if round(ln.size, 1) in heading_sizes:
                return heading_sizes.index(round(ln.size, 1)) + 1
            if ln.bold and len(text) <= 90 and not text.endswith((".", ",", ";")):
                return len(heading_sizes) + 1
            return None

        # Walk pages in order, interleaving tables at their vertical position.
        table_count = 0
        for page_no in range(1, n_pages + 1):
            lines = [ln for ln in all_body if ln.page == page_no]
            items: list[tuple[float, str, Any]] = [(ln.top, "line", ln) for ln in lines]
            items += [(top, "table", rows) for top, rows in page_tables[page_no - 1]]
            items.sort(key=lambda it: it[0])

            para: list[_Line] = []

            def flush(para: list[_Line] = para) -> None:
                if not para:
                    return
                text = ""
                for ln in para:
                    if text.endswith("-") and ln.text[:1].islower():
                        text = text[:-1] + ln.text  # rejoin a word hyphenated across lines
                    else:
                        text = f"{text} {ln.text}".strip() if text else ln.text
                sink.add_typed(text, page=para[0].page)
                para.clear()

            prev: _Line | None = None
            for _, kind, obj in items:
                if kind == "table":
                    flush()
                    prev = None
                    table_count += 1
                    table_id = f"{doc_id}-T{table_count}"
                    for r_idx, cells in enumerate(obj):
                        cells = [clean_text(c)[0] for c in cells]
                        if not any(cells):
                            continue
                        first = next((c for c in cells if c), "")
                        typed = parse_typed_number(first)
                        sink.add(
                            "table_row",
                            " | ".join(cells),
                            source="table",
                            page=page_no,
                            ref=typed.ref if typed else None,
                            ref_display=typed.display if typed else None,
                            table_id=table_id,
                            row_index=r_idx,
                            is_header_row=r_idx == 0,
                            cells=cells,
                        )
                    continue
                ln: _Line = obj
                depth = heading_depth(ln)
                if depth is not None:
                    flush()
                    typed = parse_typed_number(ln.text)
                    sink.add(
                        "heading",
                        ln.text,
                        ref=typed.ref if typed else None,
                        ref_display=typed.display if typed else None,
                        depth=depth,
                        page=page_no,
                    )
                    prev = None
                    continue
                starts_item = parse_typed_number(ln.text) is not None or is_typed_bullet(ln.text)
                gap = (ln.top - prev.bottom) if prev else 0.0
                line_height = max(ln.bottom - ln.top, 1.0)
                if prev is None or starts_item or gap > line_height * 0.9 or abs(ln.size - prev.size) > 1.0:
                    flush()
                para.append(ln)
                prev = ln
            flush()

        qa = convert_qa_tables(sink.nodes)
        warnings = sink.finish()
        if qa:
            warnings.append(f"Read {qa} question/answer pair(s) from a clarifications table.")
        if ocr_pages:
            warnings.append(
                f"Page(s) {', '.join(map(str, ocr_pages))} look scanned (an image with no text). "
                "Their content is NOT included — OCR is not built yet."
            )
        fields = _form_fields(pdf)

    status = "complete"
    message = None
    if not sink.nodes:
        status, message = "failed", "No readable text in this PDF" + (" (it appears to be scanned)." if ocr_pages else ".")
    elif ocr_pages:
        status, message = "partial", f"{len(ocr_pages)} scanned page(s) not read."
    return RfpDocument(
        **base,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        message=message,
        pages=n_pages,
        nodes=sink.nodes,
        headers_footers=headers_footers,
        form_fields=fields,
        tables=table_count,
        ocr_needed_pages=ocr_pages,
        warnings=warnings,
    )
