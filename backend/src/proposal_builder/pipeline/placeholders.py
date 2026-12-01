"""The placeholders the writer may use instead of typing a hard fact, and how code fills them.

The AI writes `{{company.phone}}` or `{{project.j01.fee}}`; Step 6 swaps in the value from
config/facts.yaml or the library card — like a mail merge — so a fact can't be misremembered,
paraphrased or borrowed from an old proposal. Two kinds:

- **inline** (`{{person.p01.name}}`) — replaced inside a sentence;
- **block** (`{{project.j01.table}}`, `{{team.table}}`) — a whole table built by code, written
  by the AI as a block on its own.

A value that is missing (a null fact, an unknown fee) becomes `[NEEDS: …]` in the text and a
line on the team's to-do list. An unknown key is an error.

A project with no "delivered by" was delivered by Symosis itself, so its legal name from the
fact sheet is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from proposal_builder.config.business import FactSheet
from proposal_builder.models.library import Library, PersonCard, ProjectCard
from proposal_builder.models.proposal import Block, Plan, PlannedSection

PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+(?:\.[a-z0-9_-]+)+)\s*\}\}")

PERSON_FIELDS = {
    "name": "full name",
    "title": "job title",
    "certifications": "certifications",
    "education": "education",
    "years_experience": "years of experience",
    "location": "work location",
    "employment": "employee / contractor / partner",
    "email": "email address",
    "phone": "phone number",
    "hours": "planned hours on this engagement",
}
PROJECT_FIELDS = {
    "client": "client name",
    "industry": "industry",
    "client_size": "client size",
    "dates": "start and end dates",
    "hours": "hours",
    "fee": "contract fee",
    "deliverables": "deliverables",
    "reference": "reference contact (name, title, email, phone)",
    "delivered_by": "legal entity that delivered it",
}
BLOCKS = {
    "team.table": "table of the team: name, role, responsibilities, planned hours (with total)",
    "company.details_table": "table of company details: legal name, address, contacts, registration numbers",
    "insurance.table": "table of current insurance policies",
}


@dataclass
class Missing:
    key: str
    needs: str


@dataclass
class Resolver:
    facts: FactSheet
    library: Library
    plan: Plan
    missing: list[Missing] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    filled: int = 0

    # ── what the writer may use ──────────────────────────────────────────────────────

    def allowed_for(self, section: PlannedSection) -> dict[str, str]:
        """Placeholder → what it means, for one section's prompt."""
        out = {f"company.{k}": k.replace("_", " ") for k in self.facts.company}
        out.update({"team.total_hours": "total planned hours", "team.size": "number of people on the team"})
        out.update({k: f"BLOCK: {v}" for k, v in BLOCKS.items()})
        for pid in section.person_ids or [a.person_id for a in self.plan.staff]:
            for f, d in PERSON_FIELDS.items():
                out[f"person.{pid}.{f}"] = d
            out[f"person.{pid}.profile"] = "BLOCK: this person's profile table"
        for jid in section.project_ids:
            for f, d in PROJECT_FIELDS.items():
                out[f"project.{jid}.{f}"] = d
            out[f"project.{jid}.table"] = "BLOCK: this project's reference table (all the fields the RFP asks for)"
            out[f"project.{jid}.experience_table"] = (
                "BLOCK: this project's past-performance table (client, period, services, outputs, delivered by)"
            )
        return out

    # ── filling ──────────────────────────────────────────────────────────────────────

    def _need(self, key: str, what: str) -> str:
        self.missing.append(Missing(key, what))
        return f"[NEEDS: {what}]"

    def _hours(self, pid: str) -> int | None:
        """Planned hours, or None when nobody has set them (0 = not set, never "0 hours")."""
        return next((a.hours for a in self.plan.staff if a.person_id == pid and a.hours > 0), None)

    def _total_hours(self) -> str:
        if not self.plan.staff or any(a.hours <= 0 for a in self.plan.staff):
            return self._need("team.total_hours", "planned hours for every team member")
        return f"{sum(a.hours for a in self.plan.staff):,}"

    def inline(self, key: str) -> str:
        parts = key.split(".")
        head = parts[0]
        if head == "company" and len(parts) == 2:
            f = self.facts.company.get(parts[1])
            if f is None:
                return self._unknown(key)
            return str(f.value) if f.value is not None else self._need(key, f"company {parts[1].replace('_', ' ')}")
        if key == "team.total_hours":
            return self._total_hours()
        if key == "team.size":
            return str(len(self.plan.staff))
        if head == "person" and len(parts) == 3:
            p = self.library.person(parts[1])
            if p is None or parts[2] not in PERSON_FIELDS:
                return self._unknown(key)
            return self._person_field(p, parts[2])
        if head == "project" and len(parts) == 3:
            j = self.library.project(parts[1])
            if j is None or parts[2] not in PROJECT_FIELDS:
                return self._unknown(key)
            return self._project_field(j, parts[2])
        return self._unknown(key)

    def _unknown(self, key: str) -> str:
        self.unknown.append(key)
        return f"[NEEDS: unknown placeholder {key}]"

    def _person_field(self, p: PersonCard, f: str) -> str:
        if f == "hours":
            h = self._hours(p.id)
            return f"{h:,}" if h is not None else self._need(f"person.{p.id}.hours", f"planned hours for {p.name}")
        value = getattr(p, f)
        if isinstance(value, list):
            return ", ".join(value) if value else self._need(f"person.{p.id}.{f}", f"{f} for {p.name}")
        if value is None or value == "":  # not stated in the sources: ask, never guess
            return self._need(f"person.{p.id}.{f}", f"{f.replace('_', ' ')} for {p.name}")
        return str(value)

    def _project_field(self, j: ProjectCard, f: str) -> str:
        if f == "dates":
            if j.start is None:
                return j.period or self._need(f"project.{j.id}.dates", f"project dates for {j.client}")
            return f"{j.start:%B %Y} – {j.end:%B %Y}" if j.end else f"{j.start:%B %Y} – ongoing"
        if f == "fee":
            return (
                f"${j.fee_usd:,}" if j.fee_usd is not None else self._need(f"project.{j.id}.fee", f"contract fee for {j.client}")
            )
        if f == "hours":
            return f"{j.hours:,}" if j.hours is not None else self._need(f"project.{j.id}.hours", f"hours for {j.client}")
        if f == "deliverables":
            return (
                ", ".join(j.deliverables)
                if j.deliverables
                else self._need(f"project.{j.id}.deliverables", f"deliverables for {j.client}")
            )
        if f == "reference":
            r = j.reference
            if r is None:
                return self._need(f"project.{j.id}.reference", f"reference contact for {j.client}")
            bits = [
                r.name,
                r.title,
                r.email or self._need(f"project.{j.id}.reference.email", f"reference email for {j.client}"),
                r.phone or self._need(f"project.{j.id}.reference.phone", f"reference phone for {j.client}"),
            ]
            if r.consent_date is None:
                self._need(f"project.{j.id}.reference.consent", f"permission from {j.client} to be listed as a reference")
            return ", ".join(bits)
        if f == "delivered_by" and not j.delivered_by:
            # Blank = Symosis delivered it itself (a partner is always named on the card).
            legal = self.facts.company.get("legal_name")
            if legal is not None and legal.value:
                return str(legal.value)
        return str(getattr(j, f) or self._need(f"project.{j.id}.{f}", f"{f.replace('_', ' ')} for {j.client}"))

    def fill_text(self, text: str) -> str:
        def sub(m: re.Match[str]) -> str:
            self.filled += 1
            return self.inline(m.group(1))

        return PLACEHOLDER.sub(sub, text)

    def block(self, key: str) -> list[Block] | None:
        """The blocks a block placeholder expands to, or None if `key` isn't a block."""
        parts = key.split(".")

        def table(rows: list[list[str]]) -> list[Block]:
            self.filled += 1
            return [Block(kind="table", text="", items=[], rows=[[self.fill_text(c) for c in r] for r in rows])]

        if key == "team.table":
            rows = [["Name", "Role", "Responsibilities", "Planned hours"]]
            for a in self.plan.staff:
                p = self.library.person(a.person_id)
                resp = p.bio.split(".")[0] if p else ""
                hours = (
                    f"{a.hours:,}" if a.hours > 0 else self._need(f"person.{a.person_id}.hours", f"planned hours for {a.name}")
                )
                rows.append([a.name, a.role, resp, hours])
            rows.append(["Total", "", "", self._total_hours()])
            return table(rows)
        if key == "company.details_table":
            labels = [
                ("Legal name", "legal_name"),
                ("Address", "address"),
                ("Phone", "phone"),
                ("Email", "email"),
                ("Website", "website"),
                ("Founded", "founded_year"),
                ("UEI", "uei"),
                ("CAGE code", "cage_code"),
                ("Proposal contact", "proposal_contact_name"),
            ]
            return table(
                [["Item", "Detail"]] + [[label, f"{{{{company.{k}}}}}"] for label, k in labels if k in self.facts.company]
            )
        if key == "insurance.table":
            rows = [["Coverage", "Carrier", "Limit", "Expires"]]
            for p in self.facts.insurance.policies:
                exp = p.expires.isoformat() if p.expires else "—"
                rows.append([p.type, p.carrier, p.limit, exp])
            return table(rows)
        if len(parts) == 3 and parts[0] == "project" and parts[2] == "table":
            j = self.library.project(parts[1])
            if j is None:
                return None
            jid = j.id
            return table(
                [
                    ["Field", "Response"],
                    ["Organization and size", f"{{{{project.{jid}.client}}}} — {{{{project.{jid}.client_size}}}}"],
                    ["Industry", f"{{{{project.{jid}.industry}}}}"],
                    ["Services provided", j.summary],
                    ["Dates", f"{{{{project.{jid}.dates}}}}"],
                    ["Hours", f"{{{{project.{jid}.hours}}}}"],
                    ["Contract fee", f"{{{{project.{jid}.fee}}}}"],
                    ["Deliverables", f"{{{{project.{jid}.deliverables}}}}"],
                    ["Delivered by", f"{{{{project.{jid}.delivered_by}}}}"],
                    ["Reference contact", f"{{{{project.{jid}.reference}}}}"],
                ]
            )
        if len(parts) == 3 and parts[0] == "project" and parts[2] == "experience_table":
            j = self.library.project(parts[1])
            if j is None:
                return None
            jid = j.id
            return table(
                [
                    ["Item", "Relevant experience"],
                    ["Client", f"{{{{project.{jid}.client}}}}"],
                    ["Period", f"{{{{project.{jid}.dates}}}}"],
                    ["Services performed", j.summary],
                    ["Representative outputs", f"{{{{project.{jid}.deliverables}}}}"],
                    ["Delivered by", f"{{{{project.{jid}.delivered_by}}}}"],
                ]
            )
        if len(parts) == 3 and parts[0] == "person" and parts[2] == "profile":
            p = self.library.person(parts[1])
            if p is None:
                return None
            pid = p.id
            return table(
                [
                    ["Field", "Detail"],
                    ["Name and title", f"{{{{person.{pid}.name}}}}, {{{{person.{pid}.title}}}}"],
                    ["Experience", f"{{{{person.{pid}.years_experience}}}} years"],
                    ["Certifications", f"{{{{person.{pid}.certifications}}}}"],
                    ["Education", f"{{{{person.{pid}.education}}}}"],
                    ["Location", f"{{{{person.{pid}.location}}}}"],
                    ["Planned hours", f"{{{{person.{pid}.hours}}}}"],
                ]
            )
        return None
