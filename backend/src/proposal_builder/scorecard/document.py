"""Loads a finished proposal (Word, PDF, text or Markdown) into sections the scorecard can
measure.

It reuses the Step 1 file readers, so a proposal is read exactly the way an RFP is:
headings with their numbers, paragraphs, and table rows kept as rows. Page headers and
footers are dropped. Words in tables are counted apart from words in paragraphs, because
good proposals put a lot in tables (Nebraska's Assumptions section is 90% table), and a
length budget that counts both the same way would push writers away from tables.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from proposal_builder.models.rfp import RfpDocument, RfpNode
from proposal_builder.pipeline.readers.docx_reader import read_docx
from proposal_builder.pipeline.readers.pdf_reader import read_pdf
from proposal_builder.pipeline.readers.text_reader import read_text


@dataclass
class Block:
    kind: str  # "heading" | "paragraph" | "table_row"
    text: str
    level: int | None = None
    ref: str | None = None

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass
class Section:
    """A top-level section: everything from one top-level heading to the next."""

    heading: str
    ref: str | None
    position: int  # index of the heading among all blocks
    blocks: list[Block] = field(default_factory=list)

    @property
    def prose_words(self) -> int:
        return sum(b.words for b in self.blocks if b.kind != "table_row")

    @property
    def table_words(self) -> int:
        return sum(b.words for b in self.blocks if b.kind == "table_row")

    @property
    def text(self) -> str:
        return "\n".join(b.text for b in self.blocks)


@dataclass
class ProposalDoc:
    path: Path
    blocks: list[Block]
    sections: list[Section]
    read_warnings: list[str]

    @property
    def text(self) -> str:
        return "\n".join(b.text for b in self.blocks)

    @property
    def headings(self) -> list[tuple[int, Block]]:
        return [(i, b) for i, b in enumerate(self.blocks) if b.kind == "heading"]

    @property
    def prose_words(self) -> int:
        return sum(b.words for b in self.blocks if b.kind != "table_row")

    @property
    def table_words(self) -> int:
        return sum(b.words for b in self.blocks if b.kind == "table_row")

    @property
    def words(self) -> int:
        return self.prose_words + self.table_words

    def paragraphs(self) -> list[str]:
        return [b.text for b in self.blocks if b.kind == "paragraph"]


def _block(n: RfpNode) -> Block | None:
    if n.kind == "heading":
        heading = n.text if not n.ref_display or n.text.startswith(n.ref_display) else f"{n.ref_display} {n.text}"
        return Block("heading", heading.strip(), level=n.level or 1, ref=n.ref)
    if n.kind == "table_row":
        return Block("table_row", " | ".join(c for c in (n.cells or [n.text]) if c).strip())
    if n.kind == "qa_item" and n.qa:
        return Block("table_row", f"{n.qa.question} | {n.qa.answer}")
    text = n.text if not n.ref_display or n.text.startswith(n.ref_display) else f"{n.ref_display} {n.text}"
    return Block("paragraph", text.strip())


def read_document(path: Path) -> RfpDocument:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return read_docx(path, "P")
    if suffix == ".pdf":
        return read_pdf(path, "P")
    if suffix in (".txt", ".md"):
        return read_text(path, "P", "md" if suffix == ".md" else "txt")
    raise ValueError(f"Can't score a {suffix or 'file without an extension'} file — use .docx, .pdf, .md or .txt.")


def load_proposal(path: Path) -> ProposalDoc:
    doc = read_document(path)
    if doc.status in ("failed", "unsupported"):
        raise ValueError(f"Could not read {path.name}: {doc.message}")
    blocks = [b for b in (_block(n) for n in doc.nodes if n.source != "footnote") if b and b.text]
    return ProposalDoc(path=path, blocks=blocks, sections=split_sections(blocks), read_warnings=list(doc.warnings))


def split_sections(blocks: list[Block]) -> list[Section]:
    """Top-level sections. The top level is the smallest heading level used; text before
    the first heading (cover page) becomes a "(front matter)" section."""
    levels = [b.level or 1 for b in blocks if b.kind == "heading"]
    top = min(levels) if levels else 1
    sections: list[Section] = [Section("(front matter)", None, -1)]
    for i, b in enumerate(blocks):
        if b.kind == "heading" and (b.level or 1) == top:
            sections.append(Section(b.text, b.ref, i, [b]))
        else:
            sections[-1].blocks.append(b)
    if not sections[0].blocks:
        sections.pop(0)
    return sections


def doc_from_sections(sections: list, path: Path | None = None) -> ProposalDoc:  # noqa: ANN001 — list[FilledSection]
    """The pipeline's own proposal (Step 6/7 sections) in the scorecard's shape, so the same
    checks grade a v2 draft and a human-written proposal."""
    blocks: list[Block] = []
    for s in sections:
        blocks.append(Block("heading", f"{s.number} {s.heading}".strip(), level=s.level))
        for b in s.blocks:
            if b.kind == "subheading":
                blocks.append(Block("heading", b.text, level=s.level + 1))
            elif b.kind == "bullets":
                blocks += [Block("paragraph", i) for i in b.items]
            elif b.kind == "table":
                blocks += [Block("table_row", " | ".join(r)) for r in b.rows]
            else:
                blocks.append(Block("paragraph", b.text))
    blocks = [b for b in blocks if b.text]
    return ProposalDoc(path=path or Path("(pipeline draft)"), blocks=blocks, sections=split_sections(blocks), read_warnings=[])
