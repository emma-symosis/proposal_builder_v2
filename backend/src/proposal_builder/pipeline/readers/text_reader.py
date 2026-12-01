"""Plain-text (.txt / .md) reader: paragraphs separated by blank lines; numbering typed in the text."""

from __future__ import annotations

import re
from pathlib import Path

from proposal_builder.models.rfp import FileType, RfpDocument, RfpNode
from proposal_builder.pipeline.readers.common import NodeSink, parse_typed_number


def _looks_like_heading(block: str) -> bool:
    return len(block) < 120 and "\n" not in block and not block.rstrip().endswith((".", ",", ";", ":"))


def read_text_nodes(doc_id: str, text: str) -> tuple[list[RfpNode], list[str]]:
    sink = NodeSink(doc_id)
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        block = block.strip()
        if not block:
            continue
        if block.startswith("#"):  # markdown heading
            level = len(block) - len(block.lstrip("#"))
            title = block.lstrip("#").strip()
            n = parse_typed_number(title)
            sink.add("heading", title, ref=n.ref if n else None, ref_display=n.display if n else None, depth=level)
        elif _looks_like_heading(block):
            n = parse_typed_number(block)
            depth = (n.ref.count(".") + 1) if n and n.style == "decimal_dotted" else 1
            sink.add("heading", block, ref=n.ref if n else None, ref_display=n.display if n else None, depth=depth)
        else:
            sink.add_typed(block)
    return sink.nodes, sink.finish()


def read_text(path: Path, doc_id: str, file_type: FileType) -> RfpDocument:
    text = path.read_text(encoding="utf-8", errors="replace")
    nodes, warnings = read_text_nodes(doc_id, text)
    return RfpDocument(
        doc_id=doc_id,
        filename=path.name,
        file_type=file_type,
        status="complete" if nodes else "failed",
        message=None if nodes else "The file contains no text.",
        nodes=nodes,
        warnings=warnings,
    )
