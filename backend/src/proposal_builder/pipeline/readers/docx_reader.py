"""Word (.docx) reader that keeps the RFP's structure.

Word does not store the numbers you see ("4.2.b", "Section III") in the text — it computes
them when displaying the document from numbering definitions (numbering.xml), the
paragraph's list level, running counters, and numbering attached to styles such as
"Heading 1". v1's reader (mammoth) kept only the stored text, so every number was lost.
This reader re-computes them the way Word does.

Also handled:
- reading order of paragraphs and tables, including content controls;
- text boxes (Word keeps a second, legacy copy of each — only the main copy is read);
- tables as rows of cells, with merged cells (horizontal spans and vertical merges);
- numbered paragraphs inside table cells still advance the counters, as in Word;
- tracked changes: insertions kept, deletions dropped;
- footnotes (kept, marked), headers/footers (kept separately, not mixed into the body);
- approximate page numbers from Word's "last rendered page break" markers;
- numbering typed into the text ("A.BIDS", "4.1"), for documents that don't use Word lists.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeET

from proposal_builder.models.rfp import RfpDocument
from proposal_builder.pipeline.readers.common import NodeSink, clean_text, convert_qa_tables, dotted_depth, parse_typed_number

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

# Containers whose contents are read separately (or not at all) — never as part of the
# surrounding paragraph's text.
_TEXTBOX = W + "txbxContent"
_SKIP = {
    W + "del",
    W + "delText",
    W + "instrText",
    W + "delInstrText",
    MC + "Fallback",
    W + "footnoteReference",
    W + "endnoteReference",
    W + "commentReference",
    W + "rPr",
    W + "pPr",
}

MAX_PARTS_BYTES = 200 * 1024 * 1024  # refuse absurdly large unpacked documents


# ── numbering engine ────────────────────────────────────────────────────────────────────


@dataclass
class _Level:
    start: int = 1
    fmt: str = "decimal"
    text: str = "%1."
    pstyle: str | None = None
    restart: int | None = None  # lvlRestart: restart after this (1-based) level; 0 = never


@dataclass
class _AbstractNum:
    levels: dict[int, _Level] = field(default_factory=dict)
    # A definition can be just a redirect to a "list style" whose own numbering holds the
    # levels (Word's numStyleLink). Heading numbering is often set up this way.
    style_link: str | None = None


@dataclass
class _Num:
    abstract_id: str
    start_overrides: dict[int, int] = field(default_factory=dict)
    level_overrides: dict[int, _Level] = field(default_factory=dict)


def _int(el: Element | None, default: int | None = None) -> int | None:
    if el is None:
        return default
    try:
        return int(el.get(W + "val", ""))
    except ValueError:
        return default


def _parse_level(lvl: Element) -> tuple[int, _Level]:
    ilvl = int(lvl.get(W + "ilvl", "0"))
    fmt_el, text_el, pstyle_el = lvl.find(W + "numFmt"), lvl.find(W + "lvlText"), lvl.find(W + "pStyle")
    return ilvl, _Level(
        start=_int(lvl.find(W + "start"), 1) or 1,
        fmt=fmt_el.get(W + "val", "decimal") if fmt_el is not None else "decimal",
        text=text_el.get(W + "val", "") if text_el is not None else "",
        pstyle=pstyle_el.get(W + "val") if pstyle_el is not None else None,
        restart=_int(lvl.find(W + "lvlRestart")),
    )


def _roman(n: int) -> str:
    out = ""
    for v, s in (
        (1000, "M"),
        (900, "CM"),
        (500, "D"),
        (400, "CD"),
        (100, "C"),
        (90, "XC"),
        (50, "L"),
        (40, "XL"),
        (10, "X"),
        (9, "IX"),
        (5, "V"),
        (4, "IV"),
        (1, "I"),
    ):
        while n >= v:
            out, n = out + s, n - v
    return out


def _letters(n: int) -> str:
    # Word's letter numbering: a..z, then aa..zz, aaa..
    if n <= 0:
        return str(n)
    return chr(96 + ((n - 1) % 26) + 1) * ((n - 1) // 26 + 1)


def format_counter(n: int, fmt: str) -> str:
    if fmt in ("lowerLetter",):
        return _letters(n)
    if fmt in ("upperLetter",):
        return _letters(n).upper()
    if fmt == "lowerRoman":
        return _roman(n).lower()
    if fmt == "upperRoman":
        return _roman(n)
    if fmt == "decimalZero":
        return f"{n:02d}"
    if fmt in ("none",):
        return ""
    return str(n)  # decimal, ordinal, cardinalText… → plain numbers are good enough as refs


@dataclass
class NumberingResult:
    display: str  # what Word shows, e.g. "4.2.b." or "•"
    is_bullet: bool
    ilvl: int


class NumberingEngine:
    def __init__(self, numbering_xml: Element | None, styles: StyleBook) -> None:
        self.abstracts: dict[str, _AbstractNum] = {}
        self.nums: dict[str, _Num] = {}
        self.styles = styles
        self.counters: dict[str, dict[int, int]] = {}
        self._started_nums: set[str] = set()
        if numbering_xml is None:
            return
        for an in numbering_xml.findall(W + "abstractNum"):
            a = _AbstractNum()
            link = an.find(W + "numStyleLink")
            a.style_link = link.get(W + "val") if link is not None else None
            for lvl in an.findall(W + "lvl"):
                i, level = _parse_level(lvl)
                a.levels[i] = level
            self.abstracts[an.get(W + "abstractNumId", "")] = a
        for num in numbering_xml.findall(W + "num"):
            abs_el = num.find(W + "abstractNumId")
            n = _Num(abstract_id=abs_el.get(W + "val", "") if abs_el is not None else "")
            for ov in num.findall(W + "lvlOverride"):
                i = int(ov.get(W + "ilvl", "0"))
                so = ov.find(W + "startOverride")
                if so is not None:
                    n.start_overrides[i] = _int(so, 1) or 1
                lvl = ov.find(W + "lvl")
                if lvl is not None:
                    n.level_overrides[i] = _parse_level(lvl)[1]
            self.nums[num.get(W + "numId", "")] = n

    def _abstract(self, num: _Num) -> tuple[str, _AbstractNum | None]:
        """The definition that actually holds the levels, following list-style redirects."""
        abstract_id = num.abstract_id
        for _ in range(5):  # redirects can chain; guard against loops
            a = self.abstracts.get(abstract_id)
            if a is None or a.levels or not a.style_link:
                return abstract_id, a
            linked_num_id, _ = self.styles.numbering_for(a.style_link)
            linked = self.nums.get(linked_num_id or "")
            if linked is None:
                return abstract_id, a
            abstract_id = linked.abstract_id
        return abstract_id, self.abstracts.get(abstract_id)

    def _level(self, num: _Num, ilvl: int) -> _Level | None:
        if ilvl in num.level_overrides:
            return num.level_overrides[ilvl]
        _, a = self._abstract(num)
        return a.levels.get(ilvl) if a else None

    def resolve(self, p_pr: Element | None, style_id: str | None) -> tuple[str, int] | None:
        """(numId, ilvl) for a paragraph: its own numbering, else its style's (inherited)."""
        num_id: str | None = None
        ilvl: int | None = None
        num_pr = p_pr.find(W + "numPr") if p_pr is not None else None
        if num_pr is not None:
            ni, il = num_pr.find(W + "numId"), num_pr.find(W + "ilvl")
            num_id = ni.get(W + "val") if ni is not None else None
            ilvl = _int(il) if il is not None else None
        if num_id is None and style_id:
            num_id, style_ilvl = self.styles.numbering_for(style_id)
            if ilvl is None:
                ilvl = style_ilvl
        if not num_id or num_id == "0" or num_id not in self.nums:
            return None
        if ilvl is None:
            # Style-linked lists: the level whose pStyle is this style.
            _, a = self._abstract(self.nums[num_id])
            ilvl = next((i for i, lv in (a.levels.items() if a else []) if style_id and lv.pstyle == style_id), 0)
        return num_id, ilvl

    def next(self, num_id: str, ilvl: int) -> NumberingResult | None:
        num = self.nums[num_id]
        level = self._level(num, ilvl)
        if level is None:
            return None
        key = self._abstract(num)[0] or num_id  # counters are shared per real definition
        counters = self.counters.setdefault(key, {})
        if num_id not in self._started_nums:
            self._started_nums.add(num_id)
            for i, start in num.start_overrides.items():
                counters.pop(i, None)
                counters[i] = start - 1
        counters[ilvl] = counters.get(ilvl, level.start - 1) + 1
        # A higher level advancing restarts deeper levels (unless lvlRestart says otherwise).
        for deeper in [i for i in counters if i > ilvl]:
            dl = self._level(num, deeper)
            if dl is None or dl.restart != 0:
                del counters[deeper]
        if level.fmt == "bullet":
            return NumberingResult(display="•", is_bullet=True, ilvl=ilvl)

        def repl(m: re.Match[str]) -> str:
            i = int(m.group(1)) - 1
            lv = self._level(num, i) or _Level()
            value = counters.get(i, lv.start)
            return format_counter(value, lv.fmt)

        return NumberingResult(display=re.sub(r"%(\d)", repl, level.text).strip(), is_bullet=False, ilvl=ilvl)


# ── styles ──────────────────────────────────────────────────────────────────────────────


class StyleBook:
    """Style names, heading levels and style-linked numbering, with basedOn inheritance."""

    def __init__(self, styles_xml: Element | None) -> None:
        self._styles: dict[str, Element] = {}
        if styles_xml is not None:
            for s in styles_xml.findall(W + "style"):
                sid = s.get(W + "styleId")
                if sid:
                    self._styles[sid] = s

    def _chain(self, style_id: str) -> list[Element]:
        out, seen = [], set()
        sid: str | None = style_id
        while sid and sid in self._styles and sid not in seen:
            seen.add(sid)
            out.append(self._styles[sid])
            based = self._styles[sid].find(W + "basedOn")
            sid = based.get(W + "val") if based is not None else None
        return out

    def name(self, style_id: str | None) -> str | None:
        if not style_id:
            return None
        s = self._styles.get(style_id)
        n = s.find(W + "name") if s is not None else None
        return n.get(W + "val") if n is not None else style_id

    def heading_level(self, style_id: str | None) -> int | None:
        """1-based outline level for heading styles (via outlineLvl or the style's name)."""
        if not style_id:
            return None
        for s in self._chain(style_id):
            ol = s.find(f"{W}pPr/{W}outlineLvl")
            if ol is not None:
                v = _int(ol)
                return None if v is None or v >= 9 else v + 1
        name = (self.name(style_id) or "").lower()
        m = re.fullmatch(r"heading\s*(\d)", name)
        if m:
            return int(m.group(1))
        return 1 if name == "title" else None

    def numbering_for(self, style_id: str) -> tuple[str | None, int | None]:
        for s in self._chain(style_id):
            np_ = s.find(f"{W}pPr/{W}numPr")
            if np_ is not None:
                ni, il = np_.find(W + "numId"), np_.find(W + "ilvl")
                return (ni.get(W + "val") if ni is not None else None), (_int(il) if il is not None else None)
        return None, None


# ── reading ─────────────────────────────────────────────────────────────────────────────


def _load(z: zipfile.ZipFile, name: str) -> Element | None:
    try:
        return SafeET.fromstring(z.read(name))
    except KeyError:
        return None


class _Reader:
    def __init__(self, z: zipfile.ZipFile, doc_id: str, body: Element) -> None:
        self.z = z
        # Word marks where it last broke pages ("lastRenderedPageBreak"). When present those
        # are the best page signal; manual page breaks are only counted when they're absent,
        # so a manual break followed by its rendered marker isn't counted twice.
        self.use_rendered_breaks = body.find(f".//{W}lastRenderedPageBreak") is not None
        self.heading_depth = 0
        self.sink = NodeSink(doc_id)
        self.styles = StyleBook(_load(z, "word/styles.xml"))
        self.numbering = NumberingEngine(_load(z, "word/numbering.xml"), self.styles)
        self.page = 1
        self.table_count = 0
        self._pending_textboxes: list[Element] = []

    # Paragraph text, honouring tracked changes, tabs, breaks; text boxes are queued.
    def _collect(self, el: Element, parts: list[str]) -> None:
        for child in el:
            tag = child.tag
            if tag in _SKIP:
                continue
            if tag == _TEXTBOX:
                self._pending_textboxes.append(child)
                continue
            if tag == MC + "AlternateContent":
                choice = child.find(MC + "Choice")
                if choice is not None:
                    self._collect(choice, parts)
                continue
            if tag == W + "t":
                parts.append(child.text or "")
            elif tag == W + "tab":
                parts.append("\t")
            elif tag in (W + "br", W + "cr"):
                if child.get(W + "type") == "page" and not self.use_rendered_breaks:
                    self.page += 1
                parts.append("\n")
            elif tag == W + "noBreakHyphen":
                parts.append("-")
            elif tag == W + "lastRenderedPageBreak" and self.use_rendered_breaks:
                self.page += 1
            else:
                self._collect(child, parts)

    def _paragraph_text(self, p: Element) -> str:
        parts: list[str] = []
        self._collect(p, parts)
        return "".join(parts)

    def _numbering_for(self, p: Element) -> tuple[NumberingResult | None, str | None]:
        p_pr = p.find(W + "pPr")
        style_el = p_pr.find(W + "pStyle") if p_pr is not None else None
        style_id = style_el.get(W + "val") if style_el is not None else None
        resolved = self.numbering.resolve(p_pr, style_id)
        return (self.numbering.next(*resolved) if resolved else None), style_id

    def paragraph(self, p: Element) -> None:
        text = self._paragraph_text(p)
        # Numbering is resolved even for empty paragraphs: Word shows (and counts) a number
        # on an empty numbered line, so skipping it would shift every later number.
        num, style_id = self._numbering_for(p)
        if text.strip():
            page = self.page
            heading = self.styles.heading_level(style_id)
            style = self.styles.name(style_id)
            if num and not num.is_bullet and num.display:
                ref = num.display.strip(" .()[]:")
                labelled = f"{num.display} {text}"
                if heading is not None:
                    self.heading_depth = heading
                    self.sink.add("heading", labelled, ref=ref, ref_display=num.display, depth=heading, page=page, style=style)
                else:
                    # Dotted numbers carry their own depth ("4.2.1" → 3); other list numbers
                    # sit under the nearest heading, one level per list indent.
                    if re.fullmatch(r"\d+(\.\d+)+", ref):
                        depth = dotted_depth(ref, self.heading_depth, self.sink.heading_numbered)
                    else:
                        depth = self.heading_depth + num.ilvl + 1
                    self.sink.add("list_item", labelled, ref=ref, ref_display=num.display, depth=depth, page=page, style=style)
            elif num and num.is_bullet:
                self.sink.add("list_item", text, ref_display="•", page=page, style=style)
            else:
                if heading is not None:
                    self.heading_depth = heading
                self.sink.add_typed(text, page=page, style=style, heading_depth=heading)
        self._flush_textboxes()

    def _flush_textboxes(self) -> None:
        boxes, self._pending_textboxes = self._pending_textboxes, []
        for box in boxes:
            for p in box.iter(W + "p"):
                text = self._paragraph_text(p)
                self._pending_textboxes.clear()  # nested boxes are rare; avoid double-reading
                if text.strip():
                    self.sink.add("paragraph", text, source="textbox", page=self.page)

    def table(self, tbl: Element) -> None:
        self.table_count += 1
        table_id = f"{self.sink.doc_id}-T{self.table_count}"
        above: dict[int, str] = {}  # column → text, for vertically merged cells
        for r_idx, tr in enumerate(tbl.findall(W + "tr")):
            cells: list[str] = []
            col = 0
            is_header = tr.find(f"{W}trPr/{W}tblHeader") is not None
            for tc in tr.findall(W + "tc"):
                tc_pr = tc.find(W + "tcPr")
                span = _int(tc_pr.find(W + "gridSpan"), 1) if tc_pr is not None else 1
                vmerge = tc_pr.find(W + "vMerge") if tc_pr is not None else None
                texts: list[str] = []
                for child in tc:
                    if child.tag == W + "p":
                        num, _ = self._numbering_for(child)
                        t = self._paragraph_text(child)
                        if t.strip():
                            texts.append(f"{num.display} {t}" if num and num.display and not num.is_bullet else t)
                    elif child.tag == W + "tbl":  # nested table: flatten into the cell
                        for p in child.iter(W + "p"):
                            t = self._paragraph_text(p)
                            if t.strip():
                                texts.append(t)
                text = clean_text("\n".join(texts))[0]
                if vmerge is not None and vmerge.get(W + "val", "continue") == "continue":
                    text = above.get(col, "")
                else:
                    above[col] = text
                cells.append(text)
                col += span or 1
            if any(c.strip() for c in cells):
                # A row whose first cell starts with a number ("1. Identify the submitting
                # organization…") is a numbered requirement: keep its number as the row's ref.
                first = next((c for c in cells if c.strip()), "")
                typed = parse_typed_number(first)
                self.sink.add(
                    "table_row",
                    " | ".join(cells),
                    source="table",
                    page=self.page,
                    ref=typed.ref if typed else None,
                    ref_display=typed.display if typed else None,
                    table_id=table_id,
                    row_index=r_idx,
                    is_header_row=is_header or r_idx == 0,
                    cells=cells,
                )
            self._flush_textboxes()

    def block(self, el: Element) -> None:
        tag = el.tag
        if tag == W + "p":
            self.paragraph(el)
        elif tag == W + "tbl":
            self.table(el)
        elif tag == W + "sdt":
            content = el.find(W + "sdtContent")
            if content is not None:
                for child in content:
                    self.block(child)
        elif tag in (W + "ins",):
            for child in el:
                self.block(child)

    def footnotes(self) -> None:
        fn = _load(self.z, "word/footnotes.xml")
        if fn is None:
            return
        for note in fn.findall(W + "footnote"):
            if note.get(W + "type") in ("separator", "continuationSeparator", "continuationNotice"):
                continue
            for p in note.iter(W + "p"):
                text = self._paragraph_text(p)
                if text.strip():
                    self.sink.add("paragraph", text, source="footnote")

    def headers_footers(self) -> list[str]:
        out: list[str] = []
        for name in sorted(n for n in self.z.namelist() if re.fullmatch(r"word/(header|footer)\d*\.xml", n)):
            root = _load(self.z, name)
            if root is None:
                continue
            for p in root.iter(W + "p"):
                parts: list[str] = []
                self._collect(p, parts)
                text = clean_text("".join(parts))[0]
                if text and text not in out:
                    out.append(text)
        self._pending_textboxes.clear()
        return out


def read_docx(path: Path, doc_id: str) -> RfpDocument:
    base = {"doc_id": doc_id, "filename": path.name, "file_type": "docx"}
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return RfpDocument(**base, status="failed", message="Not a valid .docx file (could not open it as a Word document).")  # type: ignore[arg-type]
    with z:
        if sum(i.file_size for i in z.infolist()) > MAX_PARTS_BYTES:
            return RfpDocument(**base, status="failed", message="Document is too large to read safely.")  # type: ignore[arg-type]
        root = _load(z, "word/document.xml")
        if root is None or root.find(W + "body") is None:
            return RfpDocument(**base, status="failed", message="No document body found in this .docx file.")  # type: ignore[arg-type]
        body = root.find(W + "body")
        assert body is not None
        reader = _Reader(z, doc_id, body)
        for child in body:
            reader.block(child)
        reader.footnotes()
        hf = reader.headers_footers()
        qa = convert_qa_tables(reader.sink.nodes)
        warnings = reader.sink.finish()
        if qa:
            warnings.append(f"Read {qa} question/answer pair(s) from a clarifications table.")
        if not reader.sink.nodes:
            warnings.append("No text found in this document.")
        return RfpDocument(
            **base,  # type: ignore[arg-type]
            status="complete" if reader.sink.nodes else "failed",
            message=None if reader.sink.nodes else "The document contains no readable text.",
            nodes=reader.sink.nodes,
            headers_footers=hf,
            tables=reader.table_count,
            pages=reader.page,
            pages_approximate=True,
            warnings=warnings,
        )
