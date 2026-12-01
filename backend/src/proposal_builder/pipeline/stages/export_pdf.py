"""The PDF copy of the client proposal, built from the same content as the Word file.

Why build it directly instead of converting the Word file: converting needs Word or
LibreOffice installed wherever the pipeline runs (laptops and the Azure server). reportlab
is plain Python, so the PDF works everywhere. The layout follows the Word file: title page,
contents with page numbers, the RFP's numbered headings, tables, the requirements checklist,
and `[NEEDS: …]` markers highlighted in yellow.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.doctemplate import NextPageTemplate
from reportlab.platypus.flowables import Flowable
from reportlab.platypus.tableofcontents import TableOfContents

from proposal_builder.models.proposal import Block, Plan, VerifyResult
from proposal_builder.models.solicitation import SolicitationMap
from proposal_builder.pipeline.figures import numbered

NEEDS = re.compile(r"(\[NEEDS:[^\]]*\])")
NAVY = colors.HexColor("#1B3A6B")

# The built-in PDF fonts only cover Western European characters. Swap the few symbols
# AI text commonly uses for plain equivalents so they don't print as black boxes.
_PLAIN = str.maketrans(
    {
        "≥": ">=",
        "≤": "<=",
        "→": "->",
        "←": "<-",
        "✓": "Yes",
        "✔": "Yes",
        "✗": "No",
        "≈": "~",
        "−": "-",
        "\u00a0": " ",  # non-breaking space
    }
)


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    body = ParagraphStyle("Body", parent=base["Normal"], fontName="Helvetica", fontSize=10.5, leading=14, spaceAfter=6)
    return {
        "body": body,
        "cell": ParagraphStyle("Cell", parent=body, fontSize=9, leading=11.5, spaceAfter=0),
        "bullet": ParagraphStyle("Bullet", parent=body, leftIndent=16, bulletIndent=4, spaceAfter=3),
        "title": ParagraphStyle(
            "Title",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=24,
            leading=30,
            textColor=NAVY,
            alignment=TA_CENTER,
            spaceBefore=2 * inch,
            spaceAfter=24,
        ),
        "cover": ParagraphStyle("Cover", parent=body, fontSize=12, leading=18, alignment=TA_CENTER),
        "caption": ParagraphStyle("Caption", parent=body, fontName="Helvetica-Oblique", fontSize=9, spaceBefore=2),
        "h1": ParagraphStyle(
            "H1",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=16,
            leading=20,
            textColor=NAVY,
            spaceBefore=14,
            spaceAfter=8,
            keepWithNext=True,
        ),
        "h2": ParagraphStyle(
            "H2",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=13,
            leading=17,
            textColor=NAVY,
            spaceBefore=10,
            spaceAfter=6,
            keepWithNext=True,
        ),
        "h3": ParagraphStyle(
            "H3",
            parent=body,
            fontName="Helvetica-Bold",
            fontSize=11.5,
            leading=15,
            spaceBefore=8,
            spaceAfter=4,
            keepWithNext=True,
        ),
        "h4": ParagraphStyle(
            "H4",
            parent=body,
            fontName="Helvetica-BoldOblique",
            fontSize=10.5,
            leading=14,
            spaceBefore=6,
            spaceAfter=3,
            keepWithNext=True,
        ),
    }


def _markup(text: str) -> str:
    """Plain text → reportlab's mini-HTML, with `[NEEDS: …]` markers bold on yellow."""
    out = []
    for part in NEEDS.split(text.translate(_PLAIN)):
        if not part:
            continue
        safe = escape(part)
        out.append(f'<font backColor="#FFF200"><b>{safe}</b></font>' if NEEDS.fullmatch(part) else safe)
    return "".join(out)


class _Heading(Paragraph):
    """A heading that also gets a line in the contents (levels 1–2, like the Word file)."""

    def __init__(self, text: str, style: ParagraphStyle, toc_level: int | None) -> None:
        super().__init__(_markup(text), style)
        self.toc_level = toc_level
        self.plain = text


class _ProposalDoc(BaseDocTemplate):
    def __init__(self, path: Path, header: str) -> None:
        super().__init__(str(path), pagesize=LETTER, leftMargin=inch, rightMargin=inch, topMargin=inch, bottomMargin=0.9 * inch)
        self._header = header
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="body")
        self.addPageTemplates(
            [
                PageTemplate(id="cover", frames=[frame]),
                PageTemplate(id="page", frames=[frame], onPage=self._decorate),
            ]
        )

    def _decorate(self, canvas, doc) -> None:  # noqa: ANN001
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        w, h = LETTER
        canvas.drawString(self.leftMargin, h - 0.6 * inch, self._header.translate(_PLAIN))
        canvas.drawRightString(w - self.rightMargin, 0.5 * inch, f"Page {doc.page}")
        canvas.restoreState()

    def afterFlowable(self, flowable: Flowable) -> None:  # noqa: N802 — reportlab's hook name
        if isinstance(flowable, _Heading) and flowable.toc_level is not None:
            key = f"h{id(flowable)}"
            self.canv.bookmarkPage(key)
            self.notify("TOCEntry", (flowable.toc_level, flowable.plain.translate(_PLAIN), self.page, key))


def _table(rows: list[list[str]], width: float, st: dict[str, ParagraphStyle]) -> Table:
    n = max(len(r) for r in rows)
    head = ParagraphStyle("CellHead", parent=st["cell"], fontName="Helvetica-Bold")
    data = [
        [Paragraph(_markup(r[j] if j < len(r) else ""), head if i == 0 else st["cell"]) for j in range(n)]
        for i, r in enumerate(rows)
    ]
    t = Table(data, colWidths=[width / n] * n, repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9AA5B1")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EDF5")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return t


def _blocks(blocks: list[Block], level: int, width: float, st: dict[str, ParagraphStyle]) -> list[Flowable]:
    out: list[Flowable] = []
    for b in blocks:
        if b.kind == "subheading":
            out.append(_Heading(b.text, st[f"h{min(level + 1, 4)}"], None))
        elif b.kind == "bullets":
            out += [Paragraph(_markup(i), st["bullet"], bulletText="•") for i in b.items]
        elif b.kind == "table" and b.rows:
            out += [_table(b.rows, width, st), Spacer(1, 8)]
        elif b.text:
            out.append(Paragraph(_markup(b.text), st["body"]))
    return out


def write_pdf(
    path: Path,
    *,
    smap: SolicitationMap,
    plan: Plan,
    verify: VerifyResult,
    company: str,
    test_data: bool,
    test_label: str = "the fictional test library",
) -> None:
    header = " | ".join(x for x in [company, smap.client_name, smap.solicitation_number] if x)
    if test_data:
        header += f" | TEST OUTPUT — {test_label}"
    doc = _ProposalDoc(path, header)
    st = _styles()

    story: list[Flowable] = [Paragraph(_markup(smap.solicitation_title or "Proposal"), st["title"])]
    for line in [
        f"Response to {smap.solicitation_number}" if smap.solicitation_number else "",
        f"Prepared for {smap.client_name}" if smap.client_name else "",
        f"Prepared by {company}",
        date.today().strftime("%B %-d, %Y"),
    ]:
        if line:
            story.append(Paragraph(_markup(line), st["cover"]))
    if test_data:
        note = f"[NEEDS: TEST OUTPUT built from {test_label} — not for submission]"
        story += [Spacer(1, 18), Paragraph(_markup(note), st["cover"])]
    story += [NextPageTemplate("page"), PageBreak()]

    filled = {s.key: s for s in verify.proposal.sections}
    figures = numbered(plan, verify.proposal.figures)
    for s in plan.sections:
        lvl = min(s.level, 3)
        story.append(_Heading(f"{s.number} {s.heading}".strip(), st[f"h{lvl}"], lvl - 1 if lvl <= 2 else None))
        if s.mode == "toc":
            toc = TableOfContents()
            toc.levelStyles = [
                ParagraphStyle("TOC1", parent=st["body"], fontName="Helvetica-Bold", leftIndent=0, spaceAfter=2),
                ParagraphStyle("TOC2", parent=st["body"], leftIndent=18, spaceAfter=1),
            ]
            story.append(toc)
        elif s.key in filled:  # the matrix section holds its grouped tables (Step 7)
            story += _blocks(filled[s.key].blocks, s.level, doc.width, st)
        for n, f in figures.get(s.key, []):
            image = path.parent / f.file
            if image.exists():
                with PILImage.open(image) as im:
                    w, h = im.size
                story += [
                    Image(str(image), width=doc.width, height=doc.width * h / w),
                    Paragraph(_markup(f"Figure {n}. {f.title}"), st["caption"]),
                ]

    # Two or more passes: the first finds each heading's page, the next prints the contents.
    doc.multiBuild(story)
