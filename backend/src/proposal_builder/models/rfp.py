"""What Step 1 (ingest) produces: the RFP files turned into numbered, located pieces.

Every later step points back to a piece by file + RFP reference ("4.2.b") + page, so a
requirement or outline section can always be traced to the exact place in the RFP.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FileType = Literal["pdf", "docx", "txt", "md", "doc", "xlsx", "unsupported"]

# What role a file plays. Order matters: later documents (addenda, Q&A) override earlier
# ones when they change the same fact — "the newest version wins".
DocumentRole = Literal["base_rfp", "addendum", "qa", "form", "attachment", "unknown"]

NodeKind = Literal["heading", "paragraph", "list_item", "table_row", "qa_item"]

# Where in the file the text was found. Text boxes and footnotes are kept, but marked, so a
# cover-page title or a footnote is never mistaken for body requirements.
NodeSource = Literal["body", "table", "textbox", "footnote"]

ExtractionStatus = Literal["complete", "partial", "failed", "unsupported"]


class QaFields(BaseModel):
    """A question/answer pair read from a clarifications table."""

    model_config = ConfigDict(extra="forbid")

    number: str | None = None
    question: str
    answer: str
    date: str | None = None


class RfpNode(BaseModel):
    """One located piece of RFP text — a heading, paragraph, list item, table row or Q&A item."""

    model_config = ConfigDict(extra="forbid")

    node_id: str = Field(description="Stable id within the run, e.g. 'D1-N0042'.")
    kind: NodeKind
    source: NodeSource = "body"
    ref: str | None = Field(default=None, description="The RFP's own number for this piece, normalised: '4.2.b', 'A'.")
    ref_display: str | None = Field(default=None, description="The number exactly as shown: '4.2.b.', '(a)', '•'.")
    path: list[str] = Field(
        default_factory=list, description="Refs of the enclosing sections, outermost first, ending with this piece's own ref."
    )
    level: int | None = Field(default=None, description="Depth in the document outline (1 = top).")
    text: str
    page: int | None = Field(
        default=None, description="Page number. Approximate for Word files (see RfpDocument.pages_approximate)."
    )
    style: str | None = Field(default=None, description="Word style name, when there is one.")
    # Table rows only
    table_id: str | None = None
    row_index: int | None = None
    is_header_row: bool = False
    cells: list[str] | None = None
    # Q&A items only
    qa: QaFields | None = None


class FormField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    field_type: str | None = None
    page: int | None = None


class RfpDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_id: str
    filename: str
    file_type: FileType
    role: DocumentRole = "unknown"
    # Position in the newest-wins order (0 = base RFP). Set by ingest, editable by a person.
    order: int = 0
    addendum_number: int | None = None
    issued_date: str | None = None
    pages: int | None = None
    pages_approximate: bool = False
    status: ExtractionStatus
    message: str | None = None
    nodes: list[RfpNode] = []
    # Repeating page headers/footers, kept apart from the body text.
    headers_footers: list[str] = []
    form_fields: list[FormField] = []
    tables: int = 0
    # Pages with almost no text but a large image — need OCR (not built yet), never silently empty.
    ocr_needed_pages: list[int] = []
    warnings: list[str] = []

    @property
    def char_count(self) -> int:
        return sum(len(n.text) for n in self.nodes)


class IngestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    documents: list[RfpDocument]

    @property
    def total_chars(self) -> int:
        return sum(d.char_count for d in self.documents)
