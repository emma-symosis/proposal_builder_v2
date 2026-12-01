"""What Steps 3–8 produce.

Classes marked "AI answer" are sent to Claude as the structured-output schema, so — like
Step 2 — they have no optional/nullable fields ("not stated" is an empty string or list).
The rest are built by code and can use ordinary optional fields.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


OwnerRole = Literal["bid_decision", "pricing", "signatory", "finance", "references", "staffing", "legal", "content", "other"]


class HumanInput(_Out):
    """Something only a person can supply. Raised on day one, with an owner and a due date."""

    item: str = Field(description="What is needed, in a few words.")
    why: str = Field(description="Which requirement or rule needs it.")
    owner_role: OwnerRole
    due: str = Field(description="Leave empty — code fills in a date 5 working days before the deadline.")


# ── Step 3: should we apply? ─────────────────────────────────────────────────────────────


class EntryVerdict(_Out):
    """AI answer: one entry requirement checked against the library."""

    entry_id: str = Field(description="The entry requirement's id, e.g. E1.")
    status: Literal["met", "not_met", "no_proof"] = Field(
        description="met = the evidence clearly satisfies it; not_met = the evidence shows Symosis does NOT satisfy it; "
        "no_proof = nothing in the evidence shows it either way."
    )
    evidence_ids: list[str] = Field(description="Ids of the evidence items that support the verdict (from the list given).")
    explanation: str = Field(description="One or two plain sentences.")


class QualifyAnswer(_Out):
    """AI answer for Step 3."""

    verdicts: list[EntryVerdict]
    risks: list[str] = Field(description="Other reasons this bid could fail or be unprofitable, each one sentence.")
    human_inputs: list[HumanInput] = Field(description="Things only people can supply for this bid. Leave `due` empty.")


class EntryCheck(_Out):
    entry_id: str
    requirement: str
    quote: str
    status: Literal["met", "not_met", "no_proof"]
    ai_status: str
    evidence: list[str]
    explanation: str


class QualifyMemo(_Out):
    recommendation: Literal["go", "no_go", "hold"]
    reasons: list[str]
    checks: list[EntryCheck]
    risks: list[str]
    human_inputs: list[HumanInput]
    library_source: str
    library_is_test_data: bool
    library_test_label: str = ""


# ── Step 4a: outline ─────────────────────────────────────────────────────────────────────

SectionOrigin = Literal["rfp", "house", "added"]


class DesignedSection(_Out):
    """AI answer part: one section of the proposal's outline."""

    id: str = Field(description="Your id for this section, unique: 'S1', 'S2', 'S2a'…")
    parent_id: str = Field(description="id of the section this one sits under; empty string for a top-level section.")
    heading: str = Field(description="For an RFP-required section, its heading copied exactly. Otherwise your heading.")
    origin: SectionOrigin = Field(
        description="rfp = one of the RFP's required sections; house = from the house template; "
        "added = a subsection you add, e.g. one per required specification."
    )
    template_id: str = Field(description="For house sections, the template id (e.g. 'company_overview'); else empty string.")
    rfp_ref: str = Field(description="For RFP-required sections, the RFP's label, copied exactly; else empty string.")
    section_kind: str = Field(description="One of the section kinds listed in the input.")
    purpose: str = Field(description="One sentence: what this section must do for this client.")
    requirement_ids: list[str] = Field(description="Ids of the requirements this section answers (each in one section only).")
    qa_ids: list[str] = Field(description="Ids of the Q&A answers the writer of this section must take into account, e.g. 'Q12'.")
    criteria_ids: list[str] = Field(
        description="Ids of the scoring criteria this section earns points on, e.g. ['C1']. Empty if it serves none."
    )
    change_ids: list[str] = Field(
        description="Ids of the later changes (addenda, Q&A) that alter what this section must say, e.g. ['L2']."
    )


class OutlineDesign(_Out):
    """AI answer for Step 4a."""

    sections: list[DesignedSection] = Field(description="Every section, parents before their subsections, in reading order.")
    notes: list[str] = Field(description="Short notes on choices a reviewer should know: house sections left out and why, folds.")


class OutlineResult(_Out):
    design: OutlineDesign
    fixes: list[str] = []
    prompt: dict[str, object] = {}


# ── Step 4b: AI review of the outline; team and past projects ────────────────────────────

EditAction = Literal["add_house_section", "group", "same_as", "remove"]


class OutlineEdit(_Out):
    """AI answer part: one change to the outline."""

    action: EditAction = Field(
        description="add_house_section = bring back a house template section that was left out; "
        "group = put several top-level sections under one new heading; "
        "same_as = this section repeats another one: it will only point to it; "
        "remove = drop a section that is not required by the RFP."
    )
    section_ids: list[str] = Field(
        description="group: the sections to put under the new heading, in reading order. "
        "same_as / remove: the one section concerned. add_house_section: empty."
    )
    target_id: str = Field(
        description="same_as: the section that already answers it. add_house_section: the section the new one goes "
        "after. Otherwise empty."
    )
    template_id: str = Field(description="add_house_section: the template id, e.g. 'past_performance'. Otherwise empty.")
    heading: str = Field(description="group: the new heading. Otherwise empty.")
    reason: str = Field(description="One plain sentence: why this makes the proposal better for this client.")


class PersonChoice(_Out):
    """AI answer part: one person on the proposed team."""

    person_id: str
    role: str = Field(description="Their role on this engagement, in a few words, e.g. 'Lead exercise facilitator'.")
    reason: str = Field(description="One sentence citing their card: why this person, for this RFP.")


class ProjectChoice(_Out):
    """AI answer part: one past project shown as past performance and as a reference."""

    project_id: str
    reason: str = Field(description="One sentence citing the card: why this project is the right evidence here.")


class SectionEvidence(_Out):
    """AI answer part: past projects a section's writer should cite."""

    section_id: str
    project_ids: list[str] = Field(description="1–3 project ids whose work proves what this section claims.")
    reason: str


class PlanReview(_Out):
    """AI answer for Step 4b."""

    edits: list[OutlineEdit] = Field(description="Changes to the outline; empty if it is already right.")
    team: list[PersonChoice] = Field(description="The proposed team, engagement manager first.")
    projects: list[ProjectChoice] = Field(description="The past projects to present, best first.")
    section_evidence: list[SectionEvidence] = Field(
        description="Sections (other than past performance, references and the team) whose requirements ask for "
        "experience, past examples or proof, with the projects their writer should cite."
    )
    notes: list[str] = Field(description="Anything else the people approving the plan should know, each one sentence.")


class PlanReviewResult(_Out):
    """Step 4b after code has checked the AI's answer."""

    design: OutlineDesign
    team: list[PersonChoice]
    projects: list[ProjectChoice]
    section_projects: dict[str, list[str]] = {}  # outline section id → project ids its writer should cite
    pointers: dict[str, str] = {}  # outline section id → id of the section that answers it
    changes: list[str] = []  # what was applied, with the reviewer's reasons
    refused: list[str] = []  # what code would not apply, and why
    notes: list[str] = []
    prompt: dict[str, object] = {}


# ── Step 4: plan ─────────────────────────────────────────────────────────────────────────

SectionMode = Literal["write", "toc", "matrix", "pointer"]  # pointer: one line saying which section answers it


class StaffAssignment(_Out):
    person_id: str
    name: str
    role: str
    hours: int
    reasons: list[str] = []


class ProjectPick(_Out):
    project_id: str
    client: str
    reasons: list[str]


class PlannedSection(_Out):
    key: str = Field(description="Stable id, e.g. S03.")
    number: str = Field(description="The number printed in the proposal, e.g. '3' or '6.2'.")
    heading: str
    level: int
    rfp_ref: str = ""
    section_kind: str
    required_by_rfp: bool
    origin: str = "rfp"  # rfp | house | added (by the outline step) | expanded (one per project/person, by code)
    purpose: str = ""
    mode: SectionMode = "write"
    write_last: bool = False
    budget_words: int = 0
    requirement_ids: list[str] = []
    required_content: list[str] = []
    qa_ids: list[str] = []
    scope_fact_ids: list[int] = []
    project_ids: list[str] = []
    person_ids: list[str] = []
    method_ids: list[str] = []
    standard_ids: list[str] = []
    example_id: str = ""
    points_to: str = ""  # pointer sections: the key of the section that answers this one
    criteria_ids: list[str] = []  # scoring criteria this section earns points on (C1, C2… from SolicitationMap.criteria_by_id)
    change_ids: list[str] = []  # later changes (L1, L2… from SolicitationMap.changes_by_id) that alter this section
    must_not_claim: list[str] = []  # every `may_not_claim` of the projects this section cites, combined by code


class PackageItem(_Out):
    requirement_id: str
    kind: str
    what: str
    sample_report_id: str = ""


class Plan(_Out):
    sections: list[PlannedSection]
    total_budget_words: int
    budget_basis: str
    work_types: dict[str, int]
    industries: list[str]
    staff: list[StaffAssignment]
    projects: list[ProjectPick]
    package: list[PackageItem]
    human_inputs: list[HumanInput]
    warnings: list[str]
    held_out: list[str]


# ── Step 5: write ────────────────────────────────────────────────────────────────────────


class Block(_Out):
    """AI answer part: one block of a section. Also the block shape used through Step 8."""

    kind: Literal["subheading", "paragraph", "bullets", "table", "placeholder_block"]
    text: str = Field(
        description="Subheading or paragraph text; for placeholder_block, the placeholder alone, e.g. "
        "'{{project.j01.table}}'. Empty for bullets and tables."
    )
    items: list[str] = Field(description="Bullet items (bullets only), else empty.")
    rows: list[list[str]] = Field(description="Table rows, first row is the header (table only), else empty.")


class Gap(_Out):
    needs: str = Field(description="What is missing, e.g. 'signatory name and title'.")
    requirement_id: str = Field(description="The requirement it is for, or empty string.")


class TimelinePhase(_Out):
    """AI answer part: one phase of a schedule, for the delivery timeline figure."""

    name: str = Field(description="The phase's name exactly as your text gives it.")
    start_week: int = Field(description="First week of the phase, as your text states it (week 1 = contract start).")
    end_week: int = Field(description="Last week of the phase, as your text states it.")
    deliverable: str = Field(description="What the phase hands over, as your text names it, or empty string.")


class SectionDraft(_Out):
    """AI answer for Step 5: one section."""

    blocks: list[Block]
    answered_requirement_ids: list[str] = Field(description="Requirement ids this section answers.")
    gaps: list[Gap] = Field(description="Information that was needed but not provided; each also marked [NEEDS: …] in text.")
    commitments: list[str] = Field(description="Concrete promises made (durations, hours, deliverables, response times).")
    timeline: list[TimelinePhase] = Field(
        description="Only when this section sets out a phased schedule with week ranges: the same phases and weeks as "
        "your text, for a timeline figure drawn by code. Otherwise empty."
    )


class DraftedSection(_Out):
    key: str
    draft: SectionDraft
    words: int
    budget_words: int
    attempts: int
    unknown_placeholders: list[str] = []


class GlossaryTerm(_Out):
    """AI answer part: one name or term every section must use the same way."""

    term: str = Field(description="The exact wording every section uses, e.g. 'BIT' or 'Critical'.")
    meaning: str = Field(description="What it refers to, in a few words, e.g. 'the GVI Bureau of Information Technology'.")


class TopicHome(_Out):
    """AI answer part: a topic several sections touch, and the one section that explains it in full."""

    topic: str = Field(description="A few words, e.g. 'severity levels and response targets'.")
    section: str = Field(description="Number of the one section that explains it in full, exactly as in the outline, e.g. '5.9'.")


class ProposalBrief(_Out):
    """AI answer: the shared brief every section's writer receives before anyone writes, so
    sections written separately read as one proposal."""

    storyline: str = Field(description="Two or three sentences: the one argument the whole proposal makes to this client.")
    flow: str = Field(description="One or two sentences: how the main sections follow on from each other, in reading order.")
    glossary: list[GlossaryTerm] = Field(
        description="Names and terms every section must use identically: the client and its short names, roles, phases, "
        "severity levels, deliverables. At most 15."
    )
    topic_homes: list[TopicHome] = Field(
        description="Topics more than one section would otherwise explain, each with the one section that explains it "
        "in full. At most 15."
    )


class DraftResult(_Out):
    sections: list[DraftedSection]
    brief: ProposalBrief | None = None  # the shared brief the writers received; None if it couldn't be made
    brief_notes: list[str] = []  # what code removed from the brief, or why there is none


# ── Step 6: fill in facts ────────────────────────────────────────────────────────────────

GapSource = Literal["writer", "missing_fact", "unknown_placeholder", "reviewer", "check", "plan", "qualify"]


class OpenItem(_Out):
    """One line of the team's to-do list."""

    needs: str
    where: str = ""
    requirement_id: str = ""
    source: GapSource
    owner_role: OwnerRole = "content"
    due: str = ""


class FilledSection(_Out):
    key: str
    number: str
    heading: str
    level: int
    blocks: list[Block]


FigureKind = Literal["scope", "team", "hours", "past_work", "timeline"]


class Figure(_Out):
    """A figure drawn by code (pipeline/figures.py) from checked data, shown after its section's text."""

    key: str  # the planned section it belongs to
    kind: FigureKind
    title: str
    file: str  # PNG path, relative to the run's output folder
    data: list[dict[str, object]]  # what is drawn, so reviewers and people can check it
    source: str  # where the numbers and names come from


class FilledProposal(_Out):
    sections: list[FilledSection]
    open_items: list[OpenItem]
    placeholders_filled: int
    total_hours: int
    figures: list[Figure] = []
    figure_notes: list[str] = []  # figures left out, and why


# ── Step 7: check ────────────────────────────────────────────────────────────────────────


class MatrixRow(_Out):
    requirement_id: str
    rfp_ref: str  # with its source document: "RFP J.1.a", "SOW A", "Q&A 14"
    requirement: str
    location: str
    status: str  # the team's wording (to-do list, report); never printed in the proposal
    group: str = "contents"  # contents | scope | separate (pipeline/compliance_matrix.py)
    client_status: str = ""  # what the proposal prints: Meets / Addressed / Provided separately / blank


IssueKind = Literal["repeated", "contradiction", "clarification_missed", "wrong_place", "unsupported_claim", "other"]


class ProposalIssue(_Out):
    """AI answer part: one problem only visible when reading the whole proposal."""

    kind: IssueKind = Field(
        description="repeated = the same content written out in two places; contradiction = two places disagree "
        "(numbers, hours, names, dates, commitments); clarification_missed = a published Q&A answer the proposal "
        "ignores or contradicts; wrong_place = content that belongs in another section; unsupported_claim = a "
        "claim no card or fact backs; other."
    )
    sections: list[str] = Field(description="The numbers of the sections involved, e.g. ['2.3', '7'].")
    fix_in: str = Field(
        description="The number of the ONE section whose writer should fix it, or empty string if only a person "
        "can fix it (a missing fact, a business decision)."
    )
    problem: str = Field(description="One plain sentence.")
    fix: str = Field(description="What the writer of `fix_in` should change, in one or two sentences.")
    quote: str = Field(
        description="Words copied exactly from the proposal that show the problem (up to ~200 characters); "
        "empty only for clarification_missed."
    )


class ProposalReview(_Out):
    """AI answer for Step 7's whole-proposal review."""

    issues: list[ProposalIssue] = Field(description="The problems found, most damaging first; empty if none.")


class VerifyResult(_Out):
    checks: list[dict[str, object]]
    grades: list[dict[str, object]]
    proposal_issues: list[dict[str, object]] = []  # whole-proposal review, after code checked each quote
    rewritten_sections: list[str]
    section_lengths: list[dict[str, object]]
    matrix: list[MatrixRow]
    open_items: list[OpenItem]
    proposal: FilledProposal


# ── Step 8: output ───────────────────────────────────────────────────────────────────────


class ExportResult(_Out):
    output_dir: str
    files: list[str]
    open_items: int
    scorecard_counts: dict[str, int]
