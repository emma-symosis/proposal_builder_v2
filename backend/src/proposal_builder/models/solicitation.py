"""What Step 2 (the "solicitation map") produces from one read of the whole RFP.

These classes double as the structured-output schema sent to Claude: the answer is
validated against them, so a missing field or a wrong value type fails loudly instead of
flowing into later steps. Every field is required and none is nullable: "not stated" is an empty
string (or 0 for numbers). Optional/nullable fields multiply the size of the grammar the API
compiles to enforce the schema — with ~20 of them the API rejected the request as "compiled
grammar is too large" — so they are deliberately avoided.

Every item cites `source_piece`: the id of the Step 1 piece it came from (e.g. "D2-N0042").
That is what lets code check the answer — the piece must exist and the quote must be in it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ProposalType = Literal["pen_test", "grc", "staffing", "rfi", "questionnaire"]

RequirementKind = Literal[
    "narrative",  # needs a written answer in the proposal
    "form",  # an agency form to fill in / sign
    "attachment",  # a document to attach (sample report, certificate, resume…)
    "pricing",  # price / cost content
    "portal_field",  # a value entered in an online portal, not in the document
    "admin",  # submission logistics (format, delivery, naming, copies…)
    "contract_term",  # binds the winner after award; no proposal content needed unless taking exception
]

SectionKind = Literal[
    "cover_letter",
    "executive_summary",
    "understanding",
    "compliance_summary",
    "company_overview",
    "reference_entry",
    "past_performance",  # past projects: one subsection per project is added by code
    "team",  # the proposed team: one subsection per person is added by code
    "staff_bio",
    "methodology_workstream",
    "schedule",
    "governance",  # how the engagement is run: governance, quality, information protection
    "pricing",  # price form, and the basis and terms behind it
    "assumptions",
    "requirements_matrix",
    "other",
]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Requirement(_Out):
    id: str = Field(description="Sequential id you assign: R1, R2, R3…")
    source_piece: str = Field(description="Id of the piece this comes from, exactly as shown in brackets, e.g. D2-N0042.")
    rfp_ref: str = Field(
        description="The RFP's own number for this item as shown in the piece, e.g. 'V.B' or '4.2.b'. Empty string if none."
    )
    quote: str = Field(description="Exact words copied from that piece (a sentence or phrase, max ~300 characters).")
    summary: str = Field(description="One short plain-English sentence: what Symosis must do or provide.")
    kind: RequirementKind
    mandatory: bool = Field(description="True for shall/must/required/will; false for should/may/preferred/desired.")
    scored_under: str = Field(description="Name of the evaluation criterion that scores this, if the RFP says so.")


class OutlineSectionCore(_Out):
    rfp_ref: str = Field(description="The RFP's label for this response section, e.g. 'V.C' or 'Tab C'. Empty string if none.")
    heading: str = Field(description="Exact heading text the RFP requires.")
    parent_rfp_ref: str = Field(description="rfp_ref of the parent section for nested sections, else empty string.")
    required_by_rfp: bool = Field(description="True: the outline lists only sections the RFP requires.")
    section_kind: SectionKind
    source_piece: str = Field(description="Piece where the RFP requires this section.")
    requirement_ids: list[str] = Field(description="Ids of the requirements this section must answer.")


class OutlineSection(OutlineSectionCore):
    required_content: list[str] = Field(
        description=(
            "Specific items or fields the RFP says this section must contain, in the RFP's words — e.g. for a reference: "
            "'organization size', 'dates and consulting hours', 'budget', 'contact phone and email'; for a transmittal: "
            "'signatory name and title'. A required format (e.g. 'must use the provided table') goes here too. Empty if none."
        )
    )


class ScopeFact(_Out):
    """One of the client's own scope figures — the numbers a proposal written for this client repeats back."""

    number: str = Field(description="The figure exactly as written, e.g. '600', 'six hundred (600)', '/21', 'four (4)'.")
    what: str = Field(description="What it counts, in a few words, e.g. 'live internal IP addresses'.")
    source_piece: str = Field(description="Id of the piece it comes from.")
    quote: str = Field(description="Exact words from that piece containing the figure (max ~200 characters).")


class SubmissionRules(_Out):
    page_limit_pages: int = Field(description="Page limit for the main response as a number; 0 if none is stated. Never guess.")
    page_limit_text: str = Field(description="The page-limit wording exactly as stated.")
    what_counts_toward_limit: str = Field(description="Empty string if not stated.")
    font_and_format: str = Field(description="Empty string if not stated.")
    volumes: list[str] = Field(description="Separate volumes/files the RFP requires, in order. Empty if one document.")
    delivery_method: str = Field(description="Empty string if not stated.")
    deadline: str = Field(description="Proposal due date and time from the NEWEST document that states one.")
    deadline_source_piece: str = Field(description="Empty string if not stated.")
    questions_deadline: str = Field(description="Empty string if not stated.")


class EvaluationCriterion(_Out):
    name: str
    source_piece: str = Field(description="Empty string if none.")
    rfp_ref: str = Field(description="Empty string if none.")
    points: float = Field(description="Points or percentage if stated, else 0. Never guess.")
    weight_text: str = Field(description="Weighting wording exactly as stated.")


class EntryRequirement(_Out):
    """A pass/fail must-have: failing it disqualifies the bid regardless of quality."""

    source_piece: str
    rfp_ref: str = Field(description="Empty string if none.")
    quote: str
    summary: str


class LaterChange(_Out):
    """A later document (addendum, Q&A answer) that changes or contradicts an earlier one."""

    topic: str
    earlier_piece: str = Field(description="Empty string if there is no earlier statement.")
    later_piece: str
    summary: str = Field(description="What changed: old value → new value, or the contradiction if unresolved.")
    resolved: bool = Field(description="False if the later text contradicts without clearly replacing the earlier text.")


class SolicitationMap(_Out):
    client_name: str = Field(description="The issuing organisation's full name, e.g. 'Lincoln Electric System'.")
    client_short_names: list[str] = Field(description="Acronyms or short names the RFP itself uses for the client, e.g. ['LES'].")
    solicitation_number: str = Field(description="The RFP/RFQ number, e.g. '125-26'. Empty string if none.")
    solicitation_title: str = Field(description="The title of the solicitation.")
    proposal_type: ProposalType
    response_outline_prescribed: bool = Field(description="True if the RFP dictates the structure of the response.")
    outline: list[OutlineSection]
    requirements: list[Requirement]
    rules: SubmissionRules
    evaluation: list[EvaluationCriterion]
    entry_requirements: list[EntryRequirement]
    later_changes: list[LaterChange]
    scope_facts: list[ScopeFact] = Field(
        description="Every quantity that sizes the work: counts of IPs, subnets, users, sites, apps, pages, SSIDs, staff, "
        "hours, contract length. Use the newest figure when a later file changes it."
    )
    open_questions: list[str] = Field(description="Ambiguities a person must resolve before bidding or writing.")

    def criteria_by_id(self) -> dict[str, EvaluationCriterion]:
        """The scoring criteria labelled C1, C2… in the order the RFP lists them. The outline AI
        cites these short labels instead of copying names, so code can check them exactly."""
        return {f"C{i}": e for i, e in enumerate(self.evaluation, 1)}

    def changes_by_id(self) -> dict[str, LaterChange]:
        """The later changes (addenda, Q&A) labelled L1, L2…, for the same reason."""
        return {f"L{i}": c for i, c in enumerate(self.later_changes, 1)}

    @classmethod
    def from_saved(cls, data: dict[str, object]) -> SolicitationMap:
        """Loads a map saved by an older version of Step 2, filling fields added since then
        with "not stated" values, so older traces can still be graded and compared."""
        data = dict(data)
        for key, empty in (
            ("client_name", ""),
            ("client_short_names", []),
            ("solicitation_number", ""),
            ("solicitation_title", ""),
            ("scope_facts", []),
        ):
            data.setdefault(key, empty)
        data["outline"] = [{"required_content": [], **s} for s in data.get("outline", [])]  # type: ignore[union-attr]
        return cls.model_validate(data)


# ── The two AI answer forms ─────────────────────────────────────────────────────────────
#
# Step 2 reads the RFP in two passes (the RFP text is cached, so the second is cheap). One
# form with every field was rejected by the API ("compiled grammar is too large", Nov 2026):
# lists of sub-items are what fill the API's limit, and adding scope figures and per-section
# contents to the map tipped it over. `SolicitationMap` above is the combined result that
# every later step uses; it is built by code, not sent to the AI.
# Check that the forms still fit after changing them: `uv run python scripts/check_schema_size.py`.


class MapCore(_Out):
    """AI answer, pass 1: requirements, outline, rules, scoring, must-haves, changes."""

    proposal_type: ProposalType
    response_outline_prescribed: bool = Field(description="True if the RFP dictates the structure of the response.")
    outline: list[OutlineSectionCore] = Field(description="Only the response structure the RFP requires; empty if none.")
    requirements: list[Requirement]
    rules: SubmissionRules
    evaluation: list[EvaluationCriterion]
    entry_requirements: list[EntryRequirement]
    later_changes: list[LaterChange]
    open_questions: list[str] = Field(description="Ambiguities a person must resolve before bidding or writing.")


class SectionContent(_Out):
    heading: str = Field(description="The outline section's heading, copied exactly as listed.")
    required_content: list[str] = Field(
        description="Items or fields the RFP says this section must contain, in the RFP's words, e.g. 'organization size', "
        "'dates and consulting hours', 'contact phone and email', 'use the provided table'."
    )


class RfpProfile(_Out):
    """AI answer, pass 2: who the client is, the client's scope figures, and what each section must contain."""

    client_name: str = Field(description="The issuing organisation's full name, e.g. 'Lincoln Electric System'.")
    client_short_names: list[str] = Field(description="Acronyms or short names the RFP itself uses for the client, e.g. ['LES'].")
    solicitation_number: str = Field(description="The RFP/RFQ number, e.g. '125-26'. Empty string if none.")
    solicitation_title: str = Field(description="The title of the solicitation.")
    scope_facts: list[ScopeFact] = Field(
        description="Every quantity that sizes the work: counts of IPs, subnets, users, sites, apps, pages, SSIDs, staff, "
        "hours, contract length. Use the newest figure when a later file changes it."
    )
    section_contents: list[SectionContent] = Field(
        description="For outline sections whose contents the RFP spells out. Leave sections with no stated contents out."
    )


def _key(heading: str) -> str:
    return " ".join(heading.lower().split())


def combine_map(core: MapCore, profile: RfpProfile) -> SolicitationMap:
    """The two passes' answers merged into the one map later steps use."""
    contents = {_key(c.heading): c.required_content for c in profile.section_contents}
    outline = [OutlineSection(**o.model_dump(), required_content=contents.get(_key(o.heading), [])) for o in core.outline]
    return SolicitationMap(
        **core.model_dump(exclude={"outline"}),
        outline=outline,
        client_name=profile.client_name,
        client_short_names=profile.client_short_names,
        solicitation_number=profile.solicitation_number,
        solicitation_title=profile.solicitation_title,
        scope_facts=profile.scope_facts,
    )


def split_map(smap: SolicitationMap) -> tuple[MapCore, RfpProfile]:
    """The reverse of `combine_map` (used by tests to play the AI's part)."""
    data = smap.model_dump()
    core = MapCore.model_validate(
        {k: v for k, v in data.items() if k in MapCore.model_fields}
        | {"outline": [{k: v for k, v in o.items() if k != "required_content"} for o in data["outline"]]}
    )
    profile = RfpProfile(
        client_name=smap.client_name,
        client_short_names=smap.client_short_names,
        solicitation_number=smap.solicitation_number,
        solicitation_title=smap.solicitation_title,
        scope_facts=smap.scope_facts,
        section_contents=[
            SectionContent(heading=o.heading, required_content=o.required_content) for o in smap.outline if o.required_content
        ],
    )
    return core, profile


# ── Step 2 review: a second reader checks the map against the RFP ───────────────────────

WorkItemKind = Literal["task", "deliverable", "sub_item", "preference"]
MapIssueKind = Literal[
    "missing_requirement",
    "wrong_kind",
    "wrong_mandatory",
    "wrong_section",
    "duplicate",
    "not_a_requirement",
    "deadline",
    "scoring",
    "rules",
    "entry_requirement",
    "scope_fact",
    "other",
]


class WorkItem(_Out):
    """AI answer part: one piece of the work the client is buying, as the reviewer reads it."""

    kind: WorkItemKind = Field(
        description="task = work the contractor performs; deliverable = something it hands over; sub_item = what a "
        "task or deliverable must cover; preference = experience or qualities the client prefers."
    )
    source_piece: str = Field(description="Id of the piece it comes from, exactly as shown in brackets.")
    rfp_ref: str = Field(description="The RFP's own number for it, or empty string.")
    what: str = Field(description="One short plain sentence.")
    requirement_id: str = Field(description="The map's requirement that covers it, or empty string if none does.")


class MapIssue(_Out):
    """AI answer part: one problem with the map."""

    kind: MapIssueKind
    requirement_id: str = Field(description="The map's requirement concerned, or empty string.")
    source_piece: str = Field(description="The RFP piece that shows the problem, or empty string.")
    quote: str = Field(description="Exact words from that piece, or empty string.")
    problem: str = Field(description="One plain sentence.")
    fix: str = Field(description="What the map should say instead, specific enough to apply without re-reading.")


class MapReview(_Out):
    """AI answer: the reviewer's check of the Step 2 map."""

    work: list[WorkItem] = Field(description="What the client is buying, read from the RFP before looking at the map.")
    issues: list[MapIssue] = Field(description="Every problem found, most important first; empty if the map is right.")
    verdict: str = Field(description="One or two plain sentences: how complete and correct the map is.")
