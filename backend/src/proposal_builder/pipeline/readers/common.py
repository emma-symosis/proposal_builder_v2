"""Pieces shared by every file reader (Word, PDF, plain text):

- `clean_text`       removes extraction junk such as "(cid:11)" and icon-font characters
- `parse_typed_number` recognises numbering typed into the text: "4.2.b", "A.BIDS", "(a)", "IV.", "Tab C"
- `Outline`          tracks which section each piece sits in, and warns about numbering gaps
- `NodeSink`         collects pieces with stable ids, hierarchy paths and warnings
- `convert_qa_tables` turns a clarifications table into question/answer pairs
- `convert_qa_text`  does the same for a Q&A log written as running text ("Question: … Answer: …")
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

from proposal_builder.models.rfp import NodeKind, NodeSource, QaFields, RfpNode

# ── text cleaning ───────────────────────────────────────────────────────────────────────

_CID = re.compile(r"\(cid:\d+\)")
# Private-use-area characters are icon-font glyphs (e.g. web-page icons in a printed PDF).
_PUA = re.compile("[-]")
_ZERO_WIDTH = re.compile("[​‌‍⁠﻿­]")
_SPACES = re.compile(r"[ \t  -   　]+")


def clean_text(text: str) -> tuple[str, int]:
    """Returns (cleaned text, number of junk tokens removed). Keeps line breaks."""
    removed = len(_CID.findall(text)) + len(_PUA.findall(text))
    text = _CID.sub(" ", text)
    text = _PUA.sub(" ", text)
    text = _ZERO_WIDTH.sub("", text)
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, removed


_QUOTES = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‛": "'",
        "′": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "″": '"',
        "–": "-",
        "—": "-",
        "‒": "-",
        "−": "-",
    }
)


def normalize_for_match(text: str) -> str:
    """Lower-cased, straight quotes, plain dashes, single spaces — for comparing text that
    may have been typed with curly quotes in one place and straight quotes in another."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES)
    return " ".join(text.lower().split())


# ── typed numbering ─────────────────────────────────────────────────────────────────────

NumberStyle = Literal["decimal_dotted", "decimal", "upper_letter", "lower_letter", "upper_roman", "lower_roman", "prefixed"]

_ROMAN = r"(?=[IVXLC])M{0,3}(?:C[MD]|D?C{0,3})(?:X[CL]|L?X{0,3})(?:I[XV]|V?I{0,3})"
_PREFIXES = ("section", "tab", "part", "article", "volume", "exhibit", "attachment", "appendix", "schedule")

# Each pattern: (style, regex). Order matters — first match wins.
# Numbers may be followed by whitespace, or glued straight onto a capitalised word
# ("A.BIDS/CONTRACT DOCUMENTS.", "4.1The vendor") as some RFPs are typed.
_AFTER = r"(?:\s+(?=\S)|(?=[A-Z\"“(]))"
_TYPED: list[tuple[NumberStyle, re.Pattern[str]]] = [
    # Prefix word in any case ("SECTION", "Tab"); the token itself must look like a number
    # or a capital letter, so "Schedule is proposed…" is not read as item "is".
    (
        "prefixed",
        re.compile(
            rf"^(?P<prefix>(?i:{'|'.join(_PREFIXES)}))\s+(?P<tok>[0-9]+(?:\.[0-9]+)*|[A-Z]{{1,2}}|{_ROMAN})\b[.:\-–—]?\s*"
        ),
    ),
    ("decimal_dotted", re.compile(rf"^(?P<tok>\d{{1,3}}(?:\.\d{{1,3}})+)\.?{_AFTER}")),
    ("decimal", re.compile(rf"^\(?(?P<tok>\d{{1,3}})[.)]{_AFTER}")),
    ("upper_roman", re.compile(rf"^\(?(?P<tok>{_ROMAN})[.)]{_AFTER}")),
    ("upper_letter", re.compile(rf"^\(?(?P<tok>[A-Z])[.)]{_AFTER}")),
    (
        "lower_roman",
        re.compile(r"^\((?P<tok>(?=[ivxlc])m{0,3}(?:c[md]|d?c{0,3})(?:x[cl]|l?x{0,3})(?:i[xv]|v?i{0,3}))\)\s+(?=\S)"),
    ),
    ("lower_letter", re.compile(r"^\(?(?P<tok>[a-z])[.)]\s+(?=\S)")),
]
_BULLET = re.compile(r"^[•▪◦‣∙·●○■□➢➤►–\-o]\s+(?=\S)")


@dataclass(frozen=True)
class TypedNumber:
    ref: str  # normalised, e.g. "4.2", "A", "Tab C"
    display: str  # as written, e.g. "4.2", "A.", "(a)"
    style: NumberStyle
    rest: str  # the text after the number


def parse_typed_number(text: str) -> TypedNumber | None:
    first = text.lstrip()
    for style, pat in _TYPED:
        m = pat.match(first)
        if not m:
            continue
        tok = m.group("tok")
        if style == "prefixed":
            prefix = m.group("prefix").capitalize()
            ref = tok if prefix == "Section" else f"{prefix} {tok}"
        else:
            ref = tok
        return TypedNumber(ref=ref, display=m.group(0).strip(), style=style, rest=first[m.end() :].strip())
    return None


def is_typed_bullet(text: str) -> bool:
    return bool(_BULLET.match(text.lstrip()))


def dotted_depth(ref: str, heading_depth: int, heading_numbered: bool) -> int:
    """Depth of a dotted number like "3.2". Under a numbered heading ("3 Scope") the dots
    say it all (3.2 → 2). Under an unnumbered heading the whole numbered list sits below
    it, so "3." is one level down and "3.2" two levels down."""
    dots = ref.count(".")
    return dots + 1 if heading_numbered or heading_depth == 0 else heading_depth + dots + 1


def typed_depth(n: TypedNumber, current_depth: int, heading_depth: int = 0, heading_numbered: bool = False) -> int:
    """Outline depth implied by a typed number.
    - "4.2.1" carries its own depth (see dotted_depth);
    - lower-case letters / romans are children of whatever item they follow;
    - other numbers ("1.", "A.", "IV.") are the first level under the nearest heading
      (or top level in documents without headings)."""
    if n.style == "decimal_dotted":
        return dotted_depth(n.ref, heading_depth, heading_numbered)
    if n.style in ("lower_letter", "lower_roman"):
        return current_depth + 1
    return heading_depth + 1


# ── outline / hierarchy ─────────────────────────────────────────────────────────────────


def _roman_value(tok: str) -> int | None:
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    tok = tok.lower()
    if not tok or any(c not in vals for c in tok):
        return None
    total = 0
    for i, c in enumerate(tok):
        v = vals[c]
        total += -v if i + 1 < len(tok) and vals[tok[i + 1]] > v else v
    return total


def _interpretations(ref: str) -> list[tuple[str, int]]:
    """Possible (kind, value) readings of a ref's last component. "C" or "V" can be a
    letter or a Roman numeral — the caller picks the reading that continues a sequence."""
    last = ref.split(".")[-1].split()[-1]
    if last.isdigit():
        # "3.2" and "4" are different shapes — going from 3.2 up to 4 is not a gap.
        return [(f"num{ref.count('.')}", int(last))]
    out: list[tuple[str, int]] = []
    rv = _roman_value(last)
    if rv:
        out.append(("roman_upper" if last.isupper() else "roman_lower", rv))
    if len(last) == 1 and last.isalpha():
        out.append(("upper" if last.isupper() else "lower", ord(last.lower()) - 96))
    return out


@dataclass
class Outline:
    """Tracks the chain of enclosing sections. Each entry is (depth, label); the label is
    the section's ref, or its heading text when the heading is unnumbered."""

    stack: list[tuple[int, str]] = field(default_factory=list)
    _last_sibling: dict[tuple[tuple[str, ...], str], tuple[int, str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def depth(self) -> int:
        return self.stack[-1][0] if self.stack else 0

    def context(self) -> list[str]:
        return [label for _, label in self.stack]

    def enter(self, depth: int, label: str, *, ref: str | None = None) -> list[str]:
        """Places a heading / numbered item at `depth`; returns its full path."""
        while self.stack and self.stack[-1][0] >= depth:
            self.stack.pop()
        parent = self.context()
        if ref:
            self._check_sequence(parent, ref)
        self.stack.append((depth, label))
        return [*parent, label]

    def _check_sequence(self, parent: list[str], ref: str) -> None:
        readings = _interpretations(ref)
        if not readings:
            return
        scope = tuple(parent)
        # 1) A reading that continues an existing sequence wins ("C" after "B" is a letter;
        #    "V" after "IV" is a Roman numeral).
        for kind, value in readings:
            prev = self._last_sibling.get((scope, kind))
            if prev and value == prev[0] + 1:
                self._last_sibling[(scope, kind)] = (value, ref)
                return
        # 2) Otherwise compare against an existing sequence of a matching kind, if any.
        for kind, value in readings:
            prev = self._last_sibling.get((scope, kind))
            if prev:
                # Warn only when one or two items look missing (B → D). A bigger jump means
                # these weren't really one sequence (e.g. letters scattered through a report).
                if prev[0] + 1 < value <= prev[0] + 3:
                    where = f" under {' > '.join(parent)}" if parent else ""
                    self.warnings.append(
                        f"Numbering jumps from {prev[1]} to {ref}{where} — an item may be missing or unreadable."
                    )
                self._last_sibling[(scope, kind)] = (value, ref)
                return
        # 3) First item of a new sequence: remember every reading (an "I" may start letters or numerals).
        for kind, value in readings:
            self._last_sibling[(scope, kind)] = (value, ref)


MAX_GAP_WARNINGS = 3


@dataclass
class NodeSink:
    """Collects the pieces of one document with stable ids and outline paths."""

    doc_id: str
    nodes: list[RfpNode] = field(default_factory=list)
    outline: Outline = field(default_factory=Outline)
    warnings: list[str] = field(default_factory=list)
    junk_removed: int = 0
    heading_depth: int = 0  # depth of the most recent heading — typed list numbers go under it
    heading_numbered: bool = False
    # The last typed list item's style and depth: "a)" then "b)" are siblings, not "b" inside "a".
    _last_list: tuple[str, int] | None = None

    def add(
        self,
        kind: NodeKind,
        text: str,
        *,
        ref: str | None = None,
        ref_display: str | None = None,
        depth: int | None = None,
        source: NodeSource = "body",
        page: int | None = None,
        style: str | None = None,
        **extra: object,
    ) -> RfpNode | None:
        text, removed = clean_text(text)
        self.junk_removed += removed
        if not text and kind != "table_row":
            return None
        if kind == "heading" and depth is not None:
            self.heading_depth = depth
            self.heading_numbered = ref is not None
        if depth is not None and (ref or kind == "heading"):
            path = self.outline.enter(depth, ref or text[:80], ref=ref)
            level = depth
        else:
            path = self.outline.context()
            level = None if depth is None else depth
        node = RfpNode(
            node_id=f"{self.doc_id}-N{len(self.nodes) + 1:04d}",
            kind=kind,
            source=source,
            ref=ref,
            ref_display=ref_display,
            path=path,
            level=level,
            text=text,
            page=page,
            style=style,
            **extra,  # type: ignore[arg-type]
        )
        self.nodes.append(node)
        return node

    def add_typed(
        self,
        text: str,
        *,
        source: NodeSource = "body",
        page: int | None = None,
        style: str | None = None,
        heading_depth: int | None = None,
    ) -> RfpNode | None:
        """Adds a piece whose numbering (if any) is typed into the text itself."""
        n = parse_typed_number(text)
        if heading_depth is not None:
            return self.add(
                "heading",
                text,
                ref=n.ref if n else None,
                ref_display=n.display if n else None,
                depth=heading_depth,
                source=source,
                page=page,
                style=style,
            )
        if n:
            nested_style = n.style in ("lower_letter", "lower_roman")
            if nested_style and self._last_list and self._last_list[0] == n.style:
                depth = self._last_list[1]  # same style as the previous item → its sibling
            else:
                depth = typed_depth(n, self.outline.depth, self.heading_depth, self.heading_numbered)
            self._last_list = (n.style, depth) if nested_style else None
            kind: NodeKind = "list_item" if nested_style else "paragraph"
            return self.add(kind, text, ref=n.ref, ref_display=n.display, depth=depth, source=source, page=page, style=style)
        if is_typed_bullet(text):
            return self.add("list_item", text, ref_display="•", source=source, page=page, style=style)
        return self.add("paragraph", text, source=source, page=page, style=style)

    def finish(self) -> list[str]:
        gaps = self.outline.warnings
        if len(gaps) > MAX_GAP_WARNINGS:
            # Many gaps in one file usually means its numbering couldn't be read reliably (e.g. a
            # price grid that isn't a real table), not that dozens of items are missing. One
            # summary line keeps that visible without burying genuine one-off gaps elsewhere.
            examples = "; ".join(g.split(" — ")[0] for g in gaps[:3])
            gaps = [
                f"{len(gaps)} numbering gaps in this file — its numbering may not have been read reliably; "
                f"check it by hand (e.g. {examples})."
            ]
        out = [*self.warnings, *gaps]
        if self.junk_removed:
            out.append(
                f"Removed {self.junk_removed} unreadable symbol(s) (e.g. '(cid:11)' or icon-font characters) from the text."
            )
        return out


# ── Q&A tables ──────────────────────────────────────────────────────────────────────────


def _find_col(header: list[str], *needles: str, exact: tuple[str, ...] = ()) -> int | None:
    norm = [normalize_for_match(h) for h in header]
    for i, h in enumerate(norm):
        if h in exact:
            return i
    for i, h in enumerate(norm):
        if any(n in h for n in needles):
            return i
    return None


def convert_qa_tables(nodes: list[RfpNode]) -> int:
    """Turns rows of any table whose header has a question column and an answer/response
    column into `qa_item` pieces, in place. Returns how many items were converted."""
    by_table: dict[str, list[RfpNode]] = {}
    for n in nodes:
        if n.kind == "table_row" and n.table_id:
            by_table.setdefault(n.table_id, []).append(n)
    converted = 0
    for rows in by_table.values():
        header = next((r for r in rows if r.cells and _find_col(r.cells, "question") is not None), None)
        if header is None or not header.cells:
            continue
        q = _find_col(header.cells, "question")
        a = _find_col(header.cells, "response", "answer", "reply")
        if q is None or a is None or q == a:
            continue
        num = _find_col(header.cells, "question #", "question no", exact=("#", "no", "no.", "q#", "q #", "number", "item", "ref"))
        date = _find_col(header.cells, "date asked", "date")
        header.is_header_row = True
        position = 0
        for r in rows:
            if r is header or not r.cells or r.row_index is None or header.row_index is None or r.row_index < header.row_index:
                continue
            cells = r.cells
            if max(q, a) >= len(cells) or not cells[q].strip():
                continue
            position += 1
            r.kind = "qa_item"
            r.qa = QaFields(
                # No number column (common in portal exports): number by position in the table,
                # so later steps can still say "Q37".
                number=(cells[num].strip() or None) if num is not None and num < len(cells) else str(position),
                question=cells[q].strip(),
                answer=cells[a].strip(),
                date=cells[date].strip() or None if date is not None and date < len(cells) else None,
            )
            converted += 1
    return converted


# ── Q&A written as running text ─────────────────────────────────────────────────────────
#
# Portal exports often print clarifications as text, not a table:
#     "Question: Is travel billable? Answer: Travel time is not billable. Asked: 10/6/2026 12:22 PM (CT)"
# with items split across paragraphs and pages. Iowa State, Nov 2026: 84 answers read this
# way were missed, including "Any training is in person".

_Q_MARK = re.compile(r"(?<![A-Za-z])(?:Question|Q)\s*:\s*")
_A_MARK = re.compile(r"(?<![A-Za-z])(?:Answer|Response|A)\s*:\s*")
_DATE_MARK = re.compile(
    r"(?<![A-Za-z])(?:Asked|Date asked|Submitted|Posted)\s*:\s*"
    r"(\d{1,2}/\d{1,2}/\d{2,4}(?:\s+\d{1,2}:\d{2}\s*(?:[AP]M)?)?(?:\s*\([A-Z]{2,4}\))?)?"
)
MIN_TEXT_QA = 3


def _clean(s: str) -> str:
    return " ".join(s.split())


def parse_qa_text(text: str) -> tuple[str, list[tuple[int, str, str, str | None]]]:
    """Splits running text into question/answer items.

    Returns the text before the first item, and for each item: its start offset, question,
    answer and date (the "Asked:" stamp). Whether a date stamp belongs to the item before or
    after it is decided from the document itself: if a stamp comes before the first
    question, stamps lead their items; otherwise they follow them.
    """
    qs = list(_Q_MARK.finditer(text))
    if len(qs) < MIN_TEXT_QA:
        return text, []
    first_date = _DATE_MARK.search(text)
    # Stamps lead their items only if the first one sits directly before the first question.
    dates_lead = (
        first_date is not None and first_date.start() < qs[0].start() and not text[first_date.end() : qs[0].start()].strip()
    )
    preamble_end = qs[0].start()
    if dates_lead and first_date is not None:
        preamble_end = first_date.start()
    items: list[tuple[int, str, str, str | None]] = []
    for i, q in enumerate(qs):
        end = qs[i + 1].start() if i + 1 < len(qs) else len(text)
        body = text[q.end() : end]
        a = _A_MARK.search(body)
        if a is None:
            continue
        question, rest = body[: a.start()], body[a.end() :]
        stamps = list(_DATE_MARK.finditer(rest))
        date: str | None = None
        if dates_lead:
            # The stamp at the end of this chunk belongs to the next item; this item's stamp is
            # the one just before its "Question:".
            before = list(_DATE_MARK.finditer(text[: q.start()]))
            date = _clean(before[-1].group(1) or "") if before else None
            if stamps:
                rest = rest[: stamps[-1].start()]
        elif stamps:
            date = _clean(stamps[0].group(1) or "")
            rest = rest[: stamps[0].start()]
        question, answer = _clean(question), _clean(rest)
        if question and answer:
            items.append((q.start(), question, answer, date or None))
    return text[:preamble_end], items


def convert_qa_text(doc_id: str, nodes: list[RfpNode]) -> list[RfpNode] | None:
    """Rebuilds a document's pieces when its body is a question/answer log written as text.

    The text before the first question stays as it was; every question/answer pair becomes
    one `qa_item` piece (numbered by position, page of its question). Identical pairs are
    kept once. Returns the new pieces, renumbered, or None when the text isn't a Q&A log
    (fewer than three complete pairs). Tables are left alone: `convert_qa_tables` handles them.
    """
    body = [n for n in nodes if n.kind in ("paragraph", "list_item", "heading")]
    if not body:
        return None
    starts: list[int] = []
    parts: list[str] = []
    pos = 0
    for n in body:
        starts.append(pos)
        parts.append(n.text)
        pos += len(n.text) + 1
    text = "\n".join(parts)
    preamble, items = parse_qa_text(text)
    if len(items) < MIN_TEXT_QA:
        return None

    def node_at(offset: int) -> RfpNode:
        return body[max(0, bisect.bisect_right(starts, offset) - 1)]

    first = node_at(len(preamble))
    keep = nodes[: nodes.index(first)]
    # The log starts part-way into a piece: keep that piece's leading text.
    lead = preamble[starts[body.index(first)] :].strip()
    if lead:
        keep.append(first.model_copy(update={"text": lead}))
    seen: set[tuple[str, str]] = set()
    out = list(keep)
    number = 0
    for offset, question, answer, date in items:
        if (question.lower(), answer.lower()) in seen:
            continue
        seen.add((question.lower(), answer.lower()))
        number += 1
        src = node_at(offset)
        out.append(
            RfpNode(
                node_id="",
                kind="qa_item",
                source=src.source,
                text=f"Question: {question} Answer: {answer}",
                page=src.page,
                qa=QaFields(number=str(number), question=question, answer=answer, date=date),
            )
        )
    for i, n in enumerate(out, start=1):
        n.node_id = f"{doc_id}-N{i:04d}"
    return out


# ── Q&A written as numbered questions ───────────────────────────────────────────────────
#
# Many governments publish answers as a numbered list with no "Question:/Answer:" labels:
#     "18. May the contractor directly isolate endpoints, disable accounts, block"
#     "indicators, or remediate email?"                       ← the question wraps
#     "The contractor may execute response actions when authorized…"   ← the answer
# GVI MDR, Nov 2026: 35 answers in this layout were read as 0, though they carried the
# environment figures (2,100 devices, 79 Azure VMs…) the proposal is built on.

_NUMBERED = re.compile(r"^\s*(\d{1,3})[.)]\s+(\S.*)$", re.S)
_ANSWER_KINDS = ("paragraph", "list_item", "table_row")


def _numbered_runs(nodes: list[RfpNode], kinds: tuple[str, ...]) -> list[list[tuple[int, int, str]]]:
    """Runs of pieces numbered 1, 2, 3… in order: (index, number, text after the number)."""
    runs: list[list[tuple[int, int, str]]] = []
    for i, n in enumerate(nodes):
        m = _NUMBERED.match(n.text) if n.kind in kinds else None
        if m is None:
            continue
        number = int(m.group(1))
        if runs and runs[-1][-1][1] + 1 == number:
            runs[-1].append((i, number, m.group(2)))
        else:
            runs.append([(i, number, m.group(2))])
    return runs


def convert_qa_numbered(doc_id: str, nodes: list[RfpNode]) -> list[RfpNode] | None:
    """Rebuilds a Q&A file whose questions are numbered headings followed by answer text.

    Picks the longest run of consecutively numbered headings (falling back to numbered
    paragraphs), so an earlier "1. Overview" section doesn't start the log. A question may
    wrap onto following unnumbered headings; its answer is the text up to the next question,
    or up to an unnumbered heading after the answer has begun (a new section, kept as is).
    Returns None unless at least three questions have answers. Use only on Q&A files: in an
    RFP, numbered headings are sections, not questions.
    """
    runs = _numbered_runs(nodes, ("heading",))
    if not runs or max(len(r) for r in runs) < MIN_TEXT_QA:
        runs = _numbered_runs(nodes, ("heading", "paragraph", "list_item"))
    if not runs:
        return None
    run = max(reversed(runs), key=len)  # ties: the later run (the log follows any overview)
    if len(run) < MIN_TEXT_QA:
        return None

    starts = [i for i, _, _ in run]
    items: list[tuple[int, int, int, str, str]] = []  # (start, end, number, question, answer)
    for k, (i, qno, first_line) in enumerate(run):
        limit = starts[k + 1] if k + 1 < len(run) else len(nodes)
        asked = [first_line]
        j = i + 1
        while j < limit and nodes[j].kind == "heading" and not asked[-1].rstrip().endswith("?"):
            asked.append(nodes[j].text)  # the question wraps onto the next line
            j += 1
        answered: list[str] = []
        while j < limit and nodes[j].kind != "heading":  # an unnumbered heading starts a new section
            if nodes[j].kind in _ANSWER_KINDS:
                answered.append(nodes[j].text.strip(" |"))
            j += 1
        items.append((i, j, qno, _clean(" ".join(asked)), _clean(" ".join(answered))))
    if sum(1 for *_, a in items if a) < MIN_TEXT_QA:
        return None

    out: list[RfpNode] = []
    pos = 0
    seen: set[tuple[str, str]] = set()
    for start, end, qno, question, answer in items:
        out.extend(nodes[pos:start])
        pos = end
        if not answer or (question.lower(), answer.lower()) in seen:
            continue
        seen.add((question.lower(), answer.lower()))
        src = nodes[start]
        out.append(
            RfpNode(
                node_id="",
                kind="qa_item",
                source=src.source,
                text=f"Question: {question} Answer: {answer}",
                page=src.page,
                qa=QaFields(number=str(qno), question=question, answer=answer, date=None),
            )
        )
    out.extend(nodes[pos:])
    out = [n.model_copy() for n in out]
    for i, n in enumerate(out, start=1):
        n.node_id = f"{doc_id}-N{i:04d}"
    return out
