"""The compliance matrix, laid out the way Symosis's proposals do it (Nov 2026 review of the
submitted proposals and November drafts: Nebraska, New Mexico, BPM, NCC, UMGC, Ottawa, Ohio, GVI).

- **Grouped blocks** instead of one long list: A. what the proposal must contain, B. the scope of
  work, C. documents submitted separately (forms, certificates, a separate price).
- **References name their source**: "RFP J.1.a", "SOW A", "Addendum 2 4.1", "Q&A 14", so SOW
  item A can't be mistaken for anything else.
- **Where addressed is precise**: the section the reviewer found the answer in, down to its
  subheading when the reviewer named one ("5 Project Approach — Incident Response").
- **Status is client-facing only**: "Meets" when the separate reviewer graded the answer met,
  "Addressed" when partly, "Provided separately" for separate documents; blank otherwise. Never
  an internal note ("pending", "confirm"): those go on the team's to-do list. (Farmington Hills
  and several drafts leaked internal notes into this column.)
- **Rows merged** when neighbouring requirements come from the same source, are answered in the
  same place and have the same status ("SOW B (7 items)"), as the team's matrices do.
"""

from __future__ import annotations

import re

from proposal_builder.models.proposal import Block, FilledSection, MatrixRow, Plan
from proposal_builder.models.rfp import IngestResult
from proposal_builder.models.solicitation import Requirement, SolicitationMap
from proposal_builder.scorecard.models import CheckedGrade

GROUPS = {"contents": "Proposal contents", "scope": "Scope of work", "separate": "Documents submitted separately"}
HEADER = ["RFP ref", "Requirement", "Where addressed", "Status"]
MAX_MERGED = 6
MAX_MERGED_CHARS = 320

_SOW_FILE = re.compile(r"\bsow\b|statement of work|scope of (?:work|services)", re.I)
_ADDENDUM = re.compile(r"addend(?:um|a)\s*(?:no\.?|#)?\s*(\d+|one|two|three|four|five)", re.I)
_ATTACHMENT = re.compile(r"\b(attachment|appendix|exhibit)\s+([A-Z0-9][\w.-]{0,4})", re.I)
_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5"}
# "The Contractor shall provide…" is the work; "Offerors shall describe…" is the proposal's content.
_CONTRACTOR = re.compile(
    r"\b(contractor|vendor|consultant|selected (?:firm|vendor|offeror)|awardee|provider)s?\b"
    r"[^.]{0,40}\b(shall|will|must)\b",
    re.I,
)
_PROPOSAL = re.compile(
    r"\b(proposals?|responses?|offerors?|respondents?|bidders?|proposers?|quotes?)\b[^.]{0,40}"
    r"\b(shall|must|should|will)\b[^.]{0,20}\b(include|provide|describe|submit|demonstrate|identify|list|explain)",
    re.I,
)


# Section headings that hold the work, and those that hold the submission instructions.
_SCOPE_SECTION = re.compile(
    r"scope of (?:work|services)|statement of work|\bscope\b|\btasks?\b|deliverables|specifications|"
    r"services (?:required|requested)",
    re.I,
)
_SUBMISSION_SECTION = re.compile(
    r"submi|contents of (?:the )?proposal|proposal (?:format|contents?|requirements?|response)|instructions|"
    r"response criteria|technical proposal requirements",
    re.I,
)


def _key(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())


def _piece(r: Requirement, ingest: IngestResult | None):  # noqa: ANN202 — (document, node) or (None, None)
    if ingest is None:
        return None, None
    doc = next((d for d in ingest.documents if d.doc_id == r.source_piece.split("-")[0]), None)
    node = next((n for n in doc.nodes if n.node_id == r.source_piece), None) if doc else None
    return doc, node


def _section_kind(ingest: IngestResult | None, r: Requirement) -> str:
    """ "scope" or "contents" from the nearest heading above the requirement that says which, or ""."""
    doc, node = _piece(r, ingest)
    if doc is None or node is None:
        return ""
    above = [n.text for n in doc.nodes[: doc.nodes.index(node)] if n.kind == "heading"]
    for heading in reversed(above[-3:]):  # nearest first
        if _SUBMISSION_SECTION.search(heading):
            return "contents"
        if _SCOPE_SECTION.search(heading):
            return "scope"
    return ""


def source_label(r: Requirement, ingest: IngestResult | None) -> str:
    """The requirement's reference with the document it comes from: RFP, SOW, Addendum n, Q&A, Attachment X."""
    doc, node = _piece(r, ingest)
    prefix = "RFP"
    if doc is not None:
        name = doc.filename
        if doc.role == "qa" and (node is None or node.qa is not None):
            prefix = "Q&A"
        elif doc.role == "addendum" or _ADDENDUM.search(name):
            m = _ADDENDUM.search(name)
            prefix = f"Addendum {_WORDS.get(m.group(1).lower(), m.group(1))}" if m else "Addendum"
        elif _SOW_FILE.search(name):
            prefix = "SOW"
        elif doc.role in ("form", "attachment"):
            m = _ATTACHMENT.search(name)
            prefix = f"{m.group(1).title()} {m.group(2)}" if m else "Form"
    ref = r.rfp_ref.strip()
    if prefix == "Q&A":
        ref = re.sub(r"^Q\s*", "", ref, flags=re.I)
    if not ref:
        return prefix
    if _key(ref).startswith(_key(prefix)):  # "Attachment B 3" already names its source
        return ref
    return f"{prefix} {ref}"


def _group(r: Requirement, ingest: IngestResult | None, in_text: bool) -> str:
    if r.kind in ("form", "attachment") or (r.kind == "pricing" and not in_text):
        return "separate"
    if r.kind == "narrative":
        if _PROPOSAL.search(r.quote):
            return "contents"  # "Offerors shall describe…" is about the proposal, wherever it sits
        doc, _ = _piece(r, ingest)
        if doc is not None and _SOW_FILE.search(doc.filename):
            return "scope"
        section = _section_kind(ingest, r)
        if section:
            return section
        if _CONTRACTOR.search(r.quote):
            return "scope"
    return "contents"


def build_matrix(
    smap: SolicitationMap,
    plan: Plan,
    grades: dict[str, CheckedGrade],
    *,
    ingest: IngestResult | None = None,
    filled: list[FilledSection] | None = None,
    internal_status: dict[str, str] | None = None,
) -> list[MatrixRow]:
    """One row per must-have requirement, before merging. `internal_status` maps a grade to the
    team's wording (kept for the to-do list and report; never printed in the proposal)."""
    internal_status = internal_status or {}
    written = [s for s in plan.sections if s.mode == "write"]
    holder = {rid: s for s in written for rid in s.requirement_ids}
    by_heading = {_key(s.heading): s for s in written} | {_key(f"{s.number} {s.heading}"): s for s in written}
    subheads = {s.key: {_key(b.text): b.text for b in s.blocks if b.kind == "subheading" and b.text} for s in (filled or [])}
    rows: list[MatrixRow] = []
    for r in smap.requirements:
        if not r.mandatory or r.kind in ("contract_term", "admin", "portal_field"):
            continue
        s = holder.get(r.id)
        g = grades.get(r.id)
        location = f"{s.number} {s.heading}" if s else ""
        if s and g and g.evidence_found and g.where:
            # The reviewer's own pointer to where the answer is, when it checks out.
            other = by_heading.get(_key(g.where))
            sub = subheads.get(s.key, {}).get(_key(g.where))
            if other is not None:
                location = f"{other.number} {other.heading}"
            elif sub:
                location = f"{s.number} {s.heading} — {sub}"
        group = _group(r, ingest, s is not None)
        if group == "separate":
            location, client = "Submitted separately", "Provided separately"
            status = "To be attached" if r.kind != "pricing" else "Price to be provided"
        else:
            if not location:
                location = "[NEEDS: no section answers this]"
            grade = g.grade if g else "not_graded"
            client = {"met": "Meets", "partly_met": "Addressed"}.get(grade, "")
            status = internal_status.get(grade, "Not checked") if r.kind != "pricing" else "Price to be provided"
            if r.kind == "pricing":
                client = ""
        rows.append(
            MatrixRow(
                requirement_id=r.id,
                rfp_ref=source_label(r, ingest),
                requirement=r.summary,
                location=location,
                status=status,
                group=group,
                client_status=client,
            )
        )
    order = list(GROUPS)
    return sorted(rows, key=lambda m: order.index(m.group))  # stable: keeps the RFP's order within a group


def _prefix(ref: str) -> str:
    return ref.rsplit(" ", 1)[0] if " " in ref else ref


def _merged_ref(refs: list[str]) -> str:
    unique = list(dict.fromkeys(refs))
    if len(unique) == 1:
        return unique[0] + (f" ({len(refs)} items)" if len(refs) > 1 else "")
    if len(unique) <= 3:
        return ", ".join(unique)
    first, last = unique[0], unique[-1]
    p = _prefix(first)
    return f"{first}–{last[len(p) + 1 :]}" if _prefix(last) == p and last.startswith(p + " ") else f"{first}–{last}"


def merged_rows(rows: list[MatrixRow]) -> list[list[MatrixRow]]:
    """Neighbouring rows from the same source, answered in the same place with the same status."""
    out: list[list[MatrixRow]] = []
    for m in rows:
        last = out[-1] if out else None
        if (
            last
            and last[0].group == m.group
            and last[0].location == m.location
            and last[0].client_status == m.client_status
            and _prefix(last[0].rfp_ref) == _prefix(m.rfp_ref)
            and len(last) < MAX_MERGED
            and sum(len(x.requirement) for x in last) + len(m.requirement) <= MAX_MERGED_CHARS
        ):
            last.append(m)
        else:
            out.append([m])
    return out


def matrix_blocks(rows: list[MatrixRow]) -> list[Block]:
    """The matrix as the proposal prints it: one lettered block per group, each a table."""
    blocks: list[Block] = []
    letter = 0
    for group, title in GROUPS.items():
        in_group = [m for m in rows if m.group == group]
        if not in_group:
            continue
        letter += 1
        table = [HEADER]
        for run in merged_rows(in_group):
            text = "; ".join(x.requirement.rstrip(".") for x in run) + "."
            table.append([_merged_ref([x.rfp_ref for x in run]), text, run[0].location, run[0].client_status])
        blocks.append(Block(kind="subheading", text=f"{chr(64 + letter)}. {title}", items=[], rows=[]))
        blocks.append(Block(kind="table", text="", items=[], rows=table))
    return blocks
