"""The company library as structured cards: people, past projects, method notes, example
sections from past winning proposals, and sample reports.

Hard facts (names, dates, hours, fees, certifications, reference contacts) live in these
cards and are inserted by code (Step 6). The AI only sees them to choose and to write the
"why this is relevant" sentences. Every card says whether a person has approved it for use.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Card(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceRef(_Card):
    """Where a card's facts came from: the file and the exact words, checked by code at build time."""

    file: str
    quote: str


class PersonCard(_Card):
    id: str = Field(description="Stable id used in placeholders, e.g. 'p01'.")
    name: str
    title: str
    # None / empty = not stated in the sources; proposals show [NEEDS: …] instead of a guess.
    employment: Literal["employee", "contractor", "partner"] | None = None
    location: str = ""
    email: str = Field(default="", description="Contact email as given in the person's resume or a submitted proposal.")
    phone: str = ""
    years_experience: int | None = None
    certifications: list[str] = []
    education: list[str] = []
    work_types: list[str] = Field(default=[], description="Ids from config/work_types.yaml.")
    industries: list[str] = []
    bio: str
    default_hours: int = Field(0, description="Typical hours on a fixed-scope engagement; a person adjusts them in the plan.")
    available: bool = True
    approved: bool = False
    to_confirm: list[str] = Field(default=[], description="What a person must check before this card is approved.")
    sources: list[SourceRef] = []


class ReferenceContact(_Card):
    name: str
    title: str
    email: str | None = None
    phone: str | None = None
    consent_date: date | None = Field(None, description="When the client agreed to be a reference. None = not confirmed.")


class ProjectCard(_Card):
    id: str
    client: str
    client_size: str = ""
    industry: str
    work_types: list[str]
    start: date | None = Field(None, description="None when the sources give no month/year, e.g. 'approximately 10 years'.")
    end: date | None = None
    period: str = Field("", description="The project's dates as the source states them, e.g. 'July–August 2024'.")
    hours: int | None = None
    fee_usd: int | None = None
    delivered_by: str = Field("", description="Legal entity of record, e.g. 'Symosis Security LLC' or a partner.")
    summary: str
    deliverables: list[str] = []
    outcome: str = ""
    reference: ReferenceContact | None = None
    may_not_claim: list[str] = Field(default=[], description="Things a proposal must not say about this project.")
    approved: bool = False
    to_confirm: list[str] = Field(default=[], description="What a person must check before this card is approved.")
    sources: list[SourceRef] = []


class MethodNote(_Card):
    id: str
    work_type: str
    title: str
    text: str
    steps: list[str] = []
    standards: list[str] = []
    deliverables: list[str] = []
    sources: list[SourceRef] = []


class StandardSection(_Card):
    """Approved wording for how Symosis runs an engagement — governance, quality review,
    information protection, boundaries and escalation, change control, handover. Written once
    by the team and adapted to each client by the writer. These are commitments about future
    work, not claims about past work, so they need approval rather than evidence."""

    id: str
    topic: str = Field(description="e.g. 'governance', 'quality', 'information_protection', 'change_control'.")
    title: str
    text: str
    work_types: list[str] = Field(default=[], description="Only for these types of work; empty = any engagement.")
    approved: bool = False
    sources: list[SourceRef] = []


class ExampleSection(_Card):
    """One section of a past winning proposal, shown to the writer as a style example."""

    id: str
    source_proposal: str = Field(description="Which proposal it came from — used to hide a test RFP's own proposal.")
    proposal_type: str
    section_kind: str
    heading: str
    text: str


class SampleReport(_Card):
    id: str
    title: str
    work_types: list[str]
    file: str
    approved_for_release: bool = False


class Library(_Card):
    source: str
    is_test_data: bool
    # Why a run on this library is test output; set in memory only (never in library.yaml).
    test_reason: str = ""
    people: list[PersonCard] = []
    projects: list[ProjectCard] = []
    methods: list[MethodNote] = []
    standard_sections: list[StandardSection] = []
    examples: list[ExampleSection] = []
    sample_reports: list[SampleReport] = []

    @property
    def test_label(self) -> str:
        """How test output names its source, e.g. 'the fictional test library'."""
        return self.test_reason or "the fictional test library"

    def person(self, pid: str) -> PersonCard | None:
        return next((p for p in self.people if p.id == pid), None)

    def project(self, pid: str) -> ProjectCard | None:
        return next((p for p in self.projects if p.id == pid), None)


class WorkType(_Card):
    label: str
    aliases: list[str]


class WorkTypes(_Card):
    work_types: dict[str, WorkType]
