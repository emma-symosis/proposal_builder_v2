"""Builds the real company library from the team's master documents (`pipeline library-build`).

How it stays accurate:
- **Only named files are read.** The sources are listed below. Everything else in the
  content folder is never opened, including the files the Nov 2026 review ruled out (Vendor
  Registration Master, the superseded Aug 2026 bios appendix, unredacted client reports,
  the CCDOA draft).
- **Code splits, the AI fills in.** Code cuts each master into one record per project or
  person, and the AI turns one record into one card. Reference contacts are read by code
  alone and never sent to the AI.
- **Code checks the AI's answer:**
  - every quote must be found word for word in the record;
  - every number in client-facing text must appear in the record;
  - every certification must be named in the record;
  - method notes must not name a past client.
  Anything that fails becomes a `to_confirm` item on the card, and is listed in BUILD_REPORT.md.
- **Nothing is approved.** Every card starts `approved: false`. A person approves it.
- **Rebuilding keeps people's work.** Fields only a person can supply (fees, hours,
  employment, location, reference consent, approval) are carried over from the existing
  library.yaml when a card with the same id is rebuilt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from proposal_builder.config import BusinessConfig, Settings
from proposal_builder.library import load_work_types
from proposal_builder.llm.prompts import load_prompt
from proposal_builder.models.library import Library, MethodNote, PersonCard, ProjectCard, ReferenceContact, SourceRef
from proposal_builder.observability.trace import new_run_id, trace_run
from proposal_builder.pipeline.base import build_llm, parallel_map
from proposal_builder.pipeline.readers.common import normalize_for_match
from proposal_builder.pipeline.readers.docx_reader import read_docx

STEP = "library_build"

# The approved sources, relative to the content library folder ("100 Content Library").
PROJECTS_FILE = "03 Past Performance/Symosis_Past_Performance_Long_Master_2026-10-15.docx"
REFERENCES_FILE = "03 Past Performance/Symosis_Reference_Schedule_2026-10-15.docx"
PEOPLE_SHORT_FILE = "05 Team Bios & Experience /01 Symosis_Team_Qualifications_Short_Version_2026-10-15.docx"
PEOPLE_LONG_FILE = "05 Team Bios & Experience /02 Symosis Security — Key Personnel Qualifications and Detailed Bios.docx"
METHODS_DIR = "04 Technical Methodology"

# Sections of the project master that are not vetted project profiles (the document says so).
PROJECT_STOP_HEADINGS = ("active and limited evidence", "historical candidates", "submission verification")

Industry = Literal[
    "utilities",
    "banking",
    "financial services",
    "healthcare",
    "education",
    "public sector",
    "technology",
    "insurance",
    "nonprofit",
    "manufacturing",
    "other",
]


# ── AI answer forms (one record in, one card out) ─────────────────────────────────────────


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(_Out):
    field: str = Field(description="Which field this quote supports, e.g. 'summary'.")
    quote: str = Field(description="Exact words from the record, copied character for character.")


class ProjectExtract(_Out):
    client: str
    industry: Industry
    client_size: str
    work_types: list[str]
    period: str
    start_month: str = Field(description="YYYY-MM, or empty string.")
    end_month: str = Field(description="YYYY-MM, or empty string.")
    delivered_by: str
    summary: str
    deliverables: list[str]
    outcome: str
    may_not_claim: list[str]
    to_confirm: list[str]
    evidence: list[Evidence]


class PersonExtract(_Out):
    name: str
    title: str
    years_experience: int = Field(description="0 when not stated.")
    certifications: list[str]
    education: list[str]
    work_types: list[str]
    industries: list[str]
    bio: str
    to_confirm: list[str]
    evidence: list[Evidence]


class MethodExtract(_Out):
    work_type: str
    title: str
    text: str
    steps: list[str]
    standards: list[str]
    deliverables: list[str]
    client_names_removed: list[str]


# ── Reading the masters (code only) ───────────────────────────────────────────────────────


@dataclass
class Record:
    key: str  # "PP12", "Kartik Trivedi", "Penetration Testing"
    file: str
    text: str


def _lines(path: Path) -> list[tuple[str, str]]:
    doc = read_docx(path, "D1")
    return [(n.kind, n.text.strip()) for n in doc.nodes if n.text.strip()]


def split_projects(path: Path, file: str) -> list[Record]:
    out: list[Record] = []
    current: Record | None = None
    for kind, text in _lines(path):
        if kind == "heading":
            m = re.match(r"^(PP\d+)\s+\S", text)
            if m:
                current = Record(m.group(1), file, text)
                out.append(current)
                continue
            if any(s in text.lower() for s in PROJECT_STOP_HEADINGS):
                current = None
                continue
        if current is not None:
            current.text += "\n" + text
    return out


_DATE_FORMATS = ("%B %d %Y", "%B %d, %Y", "%Y-%m-%d", "%m/%d/%Y", "%b %d %Y", "%b %d, %Y")


def _parse_date(text: str) -> date | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_references(path: Path) -> dict[str, tuple[str, ReferenceContact]]:
    """Reference schedule → {project id: (reference record id, contact)}. The first reference
    mapped to a project wins (later ones are alternates)."""
    blocks: list[tuple[str, list[str]]] = []
    for kind, text in _lines(path):
        m = re.match(r"^(R\d+)\s+\S", text) if kind == "heading" else None
        if m:
            blocks.append((m.group(1), []))
        elif blocks and kind != "heading":
            blocks[-1][1].append(text)
        elif kind == "heading":
            blocks.append(("", []))  # a section heading ends the previous record
    out: dict[str, tuple[str, ReferenceContact]] = {}
    for rid, lines in blocks:
        if not rid or not lines:
            continue
        joined = " ".join(lines)
        name_line = next((x for x in lines if "|" in x and "@" not in x and not x.lower().startswith(("source", "status"))), "")
        if not name_line:
            continue
        name, _, title = (p.strip() for p in name_line.partition("|"))
        email = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", joined)
        contact_line = next((x for x in lines if "@" in x), "")
        phone = re.search(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", contact_line)
        confirmed = re.search(r"Confirmation date:\s*([^.]+)", joined)
        consent = _parse_date(confirmed.group(1)) if confirmed else None
        contact = ReferenceContact(
            name=name,
            title=title,
            email=email.group(0) if email else None,
            phone=phone.group(0) if phone else None,
            consent_date=consent,
        )
        mapping = re.search(r"Project mapping:\s*([^.]*)", joined)
        ids: list[str] = []
        for a, b in re.findall(r"PP(\d+)(?:\s*[–-]\s*PP(\d+))?", mapping.group(1) if mapping else ""):
            ids += [f"PP{n:02d}" for n in range(int(a), int(b or a) + 1)]
        for pid in ids:
            out.setdefault(pid, (rid, contact))
    return out


def _name_key(name: str) -> tuple[str, str]:
    parts = re.sub(r"^(dr\.?|mr\.?|ms\.?)\s+", "", name.strip(), flags=re.I).split()
    return (parts[0].lower(), parts[-1].lower()) if parts else ("", "")


def person_id(name: str) -> str:
    """Stable id from the name ("Kartik Trivedi" → "kartik-trivedi"), so a rebuild never
    reshuffles who a placeholder like {{person.kartik-trivedi.name}} points at."""
    first, last = _name_key(name)
    return re.sub(r"[^a-z0-9]+", "-", f"{first} {last}").strip("-")


def _same_person(a: str, b: str) -> bool:
    (fa, la), (fb, lb) = _name_key(a), _name_key(b)
    return la == lb and (fa.startswith(fb) or fb.startswith(fa))


def split_people(short_path: Path, short_file: str, long_path: Path, long_file: str) -> list[Record]:
    """One record per person: their summary-table row plus their long bio, matched by name
    ("Greg Paik" = "Gregory Paik"; "Rutwik Patel" ≠ "Dave Patel")."""
    people: list[Record] = []
    for kind, text in _lines(short_path):
        if kind != "table_row" or text.lower().startswith("name |"):
            continue
        name = text.split("|")[0].strip()
        if name and not any(_same_person(name, p.key) for p in people):
            people.append(Record(name, short_file, f"[Summary row — {short_file}]\n{text}"))
    for kind, text in _lines(long_path):
        if kind != "table_row" or text.lower().startswith("name and proposed role"):
            continue
        name = text.split("\n")[0].split("|")[0].strip()
        match = next((p for p in people if _same_person(name, p.key)), None)
        if match is None:
            match = Record(name, long_file, "")
            people.append(match)
        match.text += f"\n[Detailed bio — {long_file}]\n{text}"
    return people


def read_methods(folder: Path, rel: str) -> list[Record]:
    out = []
    for path in sorted(folder.glob("*.docx")):
        if path.name.startswith("~$"):
            continue
        text = "\n".join(t for _, t in _lines(path))
        out.append(Record(path.stem, f"{rel}/{path.name}", text))
    return out


# ── Code checks ───────────────────────────────────────────────────────────────────────────


def found(quote: str, source: str) -> bool:
    q = normalize_for_match(quote).strip(" .")
    return bool(q) and q in normalize_for_match(source)


_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def unsupported_numbers(text: str, source: str) -> list[str]:
    """Numbers in `text` that don't appear in the source (a made-up figure)."""
    have = {n.replace(",", "") for n in _NUMBER.findall(source)}
    return sorted({n for n in _NUMBER.findall(text) if n.replace(",", "") not in have})


_NAME = re.compile(r"\b[A-Z][A-Za-z0-9&'’-]+")
# Ordinary words that open a sentence; everything else capitalised must be in the source.
_COMMON = {
    "Symosis",
    "He",
    "She",
    "His",
    "Her",
    "They",
    "Their",
    "The",
    "This",
    "That",
    "These",
    "Those",
    "It",
    "Its",
    "In",
    "At",
    "As",
    "On",
    "For",
    "With",
    "By",
    "From",
    "To",
    "Of",
    "And",
    "Or",
    "A",
    "An",
    "Earlier",
    "Previously",
    "Before",
    "After",
    "Over",
    "Across",
    "During",
    "Each",
    "Every",
    "All",
    "Both",
    "Work",
    "Review",
    "Testing",
    "Assessment",
}


def unsupported_names(text: str, source: str) -> list[str]:
    """Capitalised words in `text` found nowhere in the source (any case): a company, product
    or place the AI brought in from general knowledge."""
    src = normalize_for_match(source)
    words = {re.sub(r"(?:['’]s|['’])$", "", w) for w in _NAME.findall(text)}  # "SBCERA's" → "SBCERA"
    return sorted(w for w in words if w and w not in _COMMON and normalize_for_match(w) not in src)


def _month(value: str, source: str) -> date | None:
    m = re.fullmatch(r"(\d{4})-(\d{2})", value.strip())
    if not m or m.group(1) not in source:  # the year must be in the record
        return None
    return date(int(m.group(1)), int(m.group(2)), 1)


@dataclass
class Issues:
    by_card: dict[str, list[str]] = field(default_factory=dict)

    def add(self, card: str, problem: str) -> None:
        self.by_card.setdefault(card, []).append(problem)


def _evidence(e: list[Evidence], rec: Record, card: str, issues: Issues) -> tuple[list[SourceRef], set[str]]:
    refs, failed = [], set()
    for ev in e:
        if found(ev.quote, rec.text):
            refs.append(SourceRef(file=rec.file, quote=ev.quote))
        else:
            failed.add(ev.field)
            issues.add(card, f"quote for '{ev.field}' not found in the source: \"{ev.quote[:80]}\"")
    return refs, failed


def _valid_work_types(ids: list[str], known: set[str], card: str, issues: Issues) -> list[str]:
    bad = [w for w in ids if w not in known]
    for w in bad:
        issues.add(card, f"unknown work type '{w}' dropped")
    return [w for w in ids if w in known]


def project_card(
    rec: Record, x: ProjectExtract, refs: dict[str, tuple[str, ReferenceContact]], known: set[str], issues: Issues
) -> ProjectCard:
    cid = rec.key.lower()
    sources, failed = _evidence(x.evidence, rec, cid, issues)
    to_confirm = list(x.to_confirm)
    for f in sorted(failed):
        to_confirm.append(f"{f}: wording could not be matched to the master — check it")
    for f, text in (("summary", x.summary), ("outcome", x.outcome)):
        if bad := unsupported_numbers(text, rec.text):
            issues.add(cid, f"{f} has numbers not in the source: {', '.join(bad)}")
            to_confirm.append(f"{f}: numbers {', '.join(bad)} are not in the master — check them")
        if bad := unsupported_names(text, rec.text):
            issues.add(cid, f"{f} has names not in the source: {', '.join(bad)}")
            to_confirm.append(f"{f}: {', '.join(bad)} not in the master — check them")
    start, end = _month(x.start_month, rec.text), _month(x.end_month, rec.text)
    if x.start_month and start is None:
        issues.add(cid, f"start month '{x.start_month}' not supported by the record — left empty")
    reference = None
    if rec.key in refs:
        rid, reference = refs[rec.key]
        sources.append(SourceRef(file=REFERENCES_FILE, quote=f"{rid} {reference.name}"))
    return ProjectCard(
        id=cid,
        client=x.client,
        client_size=x.client_size,
        industry=x.industry,
        work_types=_valid_work_types(x.work_types, known, cid, issues),
        start=start,
        end=end,
        period=x.period,
        delivered_by=x.delivered_by,
        summary=x.summary,
        deliverables=x.deliverables,
        outcome=x.outcome,
        reference=reference,
        may_not_claim=x.may_not_claim,
        approved=False,
        to_confirm=to_confirm,
        sources=sources,
    )


def person_card(pid: str, rec: Record, x: PersonExtract, known: set[str], issues: Issues) -> PersonCard:
    sources, failed = _evidence(x.evidence, rec, pid, issues)
    to_confirm = list(x.to_confirm) + [f"{f}: wording could not be matched to the source — check it" for f in sorted(failed)]
    certs = []
    for c in x.certifications:
        if found(c, rec.text):
            certs.append(c)
        else:
            issues.add(pid, f"certification '{c}' not named in the source — dropped")
            to_confirm.append(f"certification '{c}' (not found as written)")
    if bad := unsupported_numbers(x.bio, rec.text):
        issues.add(pid, f"bio has numbers not in the source: {', '.join(bad)}")
        to_confirm.append(f"bio: numbers {', '.join(bad)} are not in the source — check them")
    if bad := unsupported_names(x.bio, rec.text):
        issues.add(pid, f"bio has names not in the source: {', '.join(bad)}")
        to_confirm.append(f"bio: {', '.join(bad)} not in the source — check them")
    years = x.years_experience if x.years_experience and str(x.years_experience) in rec.text else None
    if x.years_experience and years is None:
        issues.add(pid, f"years of experience {x.years_experience} not in the source — left empty")
    return PersonCard(
        id=pid,
        name=x.name,
        title=x.title,
        employment=None,
        location="",
        years_experience=years,
        certifications=certs,
        education=x.education,
        work_types=_valid_work_types(x.work_types, known, pid, issues),
        industries=x.industries,
        bio=x.bio,
        default_hours=0,
        available=True,
        approved=False,
        to_confirm=to_confirm,
        sources=sources,
    )


def method_card(mid: str, rec: Record, x: MethodExtract, known: set[str], client_names: list[str], issues: Issues) -> MethodNote:
    if x.work_type not in known:
        issues.add(mid, f"unknown work type '{x.work_type}' — set to grc_assessment; fix by hand")
    body = "\n".join([x.title, x.text, *x.steps, *x.deliverables])
    leaked = [n for n in client_names if len(n) > 3 and re.search(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])", body)]
    for n in leaked:
        issues.add(mid, f"still names a past client: '{n}' — remove it by hand")
    if bad := unsupported_names(body, rec.text):
        issues.add(mid, f"names not in the source document: {', '.join(bad)} — check them")
    if x.client_names_removed:
        issues.add(mid, f"client names removed: {', '.join(x.client_names_removed)}")
    return MethodNote(
        id=mid,
        work_type=x.work_type if x.work_type in known else "grc_assessment",
        title=x.title,
        text=x.text,
        steps=x.steps,
        standards=[s for s in x.standards if found(s, rec.text)],
        deliverables=x.deliverables,
        sources=[SourceRef(file=rec.file, quote=rec.text.split("\n")[0][:120])],
    )


# ── Keeping people's edits across rebuilds ────────────────────────────────────────────────

PERSON_KEEP = ("employment", "location", "email", "phone", "default_hours", "available", "approved")
PROJECT_KEEP = ("fee_usd", "hours", "approved")
# Cards enriched by hand from resumes and submitted proposals carry a source whose file starts
# with this; a rebuild keeps their checked details instead of re-reading the older team summaries.
ENRICHED = "Enrichment:"
PERSON_KEEP_ENRICHED = ("certifications", "education", "years_experience", "to_confirm", "bio", "title", "sources")


def _enriched(card: PersonCard | ProjectCard | MethodNote) -> bool:
    return any(s.file.startswith(ENRICHED) for s in card.sources)


def carry_over(new: Library, old: Library | None) -> None:
    """Keep people's edits, and keep cards a person added by hand (ids the build doesn't produce)."""
    if old is None:
        return
    old_people = {p.id: p for p in old.people}
    for p in new.people:
        if o := old_people.get(p.id):
            for f in PERSON_KEEP + (PERSON_KEEP_ENRICHED if _enriched(o) else ()):
                setattr(p, f, getattr(o, f))
            if o.years_experience is not None and p.years_experience is None:
                p.years_experience = o.years_experience
    old_projects = {j.id: j for j in old.projects}
    for j in new.projects:
        if o := old_projects.get(j.id):
            for f in PROJECT_KEEP:
                setattr(j, f, getattr(o, f))
            if o.start and j.start is None:
                j.start, j.end = o.start, o.end
            if o.delivered_by and not j.delivered_by:
                j.delivered_by = o.delivered_by
            if j.reference and o.reference and o.reference.consent_date and o.reference.name == j.reference.name:
                j.reference.consent_date = o.reference.consent_date
            if _enriched(o):
                new.projects[new.projects.index(j)] = o
    for kind in ("people", "projects", "methods"):
        have = {c.id for c in getattr(new, kind)}
        getattr(new, kind).extend(c for c in getattr(old, kind) if c.id not in have)


# ── The build ─────────────────────────────────────────────────────────────────────────────

PARTS = ("projects", "people", "methods")


def _ask(llm: Any, prompt_name: str, form: type[BaseModel], prompts_dir: Path, task: str, rec: Record) -> Any:
    prompt = load_prompt(prompts_dir, prompt_name)
    user = f'{task}\n\n<record file="{rec.file}">\n{rec.text}\n</record>'
    meta = {"call": f"{prompt_name}:{rec.key}", "prompt_version": prompt.version}
    return llm.call(STEP, form, system=prompt.text, user=user, meta=meta)


def build_library(
    source: Path,
    out_dir: Path,
    settings: Settings,
    config: BusinessConfig,
    *,
    parts: tuple[str, ...] = PARTS,
    llm_client: Any | None = None,
    limit: int = 0,
    workers: int = 6,
) -> tuple[Library, Issues, str]:
    """Builds `out_dir/library.yaml` (and BUILD_REPORT.md) from the content folder `source`."""
    known_wt = load_work_types(settings.config_dir).work_types
    known = set(known_wt)
    wt_list = "\n".join(f"- {k}: {v.label}" for k, v in known_wt.items())
    issues = Issues()
    out_path = out_dir / "library.yaml"
    old = Library.model_validate(yaml.safe_load(out_path.read_text(encoding="utf-8"))) if out_path.exists() else None
    lib = old.model_copy(deep=True) if old else Library(source="", is_test_data=False)
    lib.source = f"Built by `pipeline library-build` from {source.name} on {date.today().isoformat()}"
    lib.is_test_data = False
    llm = build_llm(settings, config, llm_client)
    run_id = new_run_id()

    with trace_run(
        run_id,
        settings.traces_dir,
        label="library-build",
        enabled=settings.trace_enabled,
        meta={"input": str(source), "parts": list(parts)},
    ):
        projects: list[ProjectCard] = []
        if "projects" in parts:
            recs = split_projects(source / PROJECTS_FILE, PROJECTS_FILE)
            recs = recs[:limit] if limit else recs
            refs = parse_references(source / REFERENCES_FILE)
            task = f"Work type ids:\n{wt_list}\n\nTurn this past-performance record into a library card."
            answers = parallel_map(
                lambda r: _ask(llm, "library_project", ProjectExtract, settings.prompts_dir, task, r), recs, workers=workers
            )
            projects = [project_card(r, x, refs, known, issues) for r, x in zip(recs, answers, strict=True)]
            lib.projects = projects

        if "people" in parts:
            recs = split_people(source / PEOPLE_SHORT_FILE, PEOPLE_SHORT_FILE, source / PEOPLE_LONG_FILE, PEOPLE_LONG_FILE)
            recs = recs[:limit] if limit else recs
            task = f"Work type ids:\n{wt_list}\n\nTurn this person's entries into a library card."
            answers = parallel_map(
                lambda r: _ask(llm, "library_person", PersonExtract, settings.prompts_dir, task, r), recs, workers=workers
            )
            lib.people = [person_card(person_id(r.key), r, x, known, issues) for r, x in zip(recs, answers, strict=True)]

        if "methods" in parts:
            recs = read_methods(source / METHODS_DIR, METHODS_DIR)
            recs = recs[:limit] if limit else recs
            clients = sorted({j.client for j in (projects or lib.projects)} | {"SBCERA", "KCERA", "TRS", "CCDOA"})
            task = f"Work type ids:\n{wt_list}\n\nTurn this methodology document into a reusable method note."
            answers = parallel_map(
                lambda r: _ask(llm, "library_method", MethodExtract, settings.prompts_dir, task, r), recs, workers=workers
            )
            pairs = enumerate(zip(recs, answers, strict=True), 1)
            lib.methods = [method_card(f"m{i:02d}", r, x, known, clients, issues) for i, (r, x) in pairs]

    carry_over(lib, old)
    out_dir.mkdir(parents=True, exist_ok=True)
    header = (
        "# The REAL company library — built by `pipeline library-build`. Never commit this file.\n"
        "# Every card starts approved: false. Check its to_confirm items and sources, then approve it.\n"
        "# Fees, hours, employment, location and reference consent are kept when the library is rebuilt.\n\n"
    )
    data = lib.model_dump(mode="json")
    out_path.write_text(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")
    (out_dir / "BUILD_REPORT.md").write_text(build_report(lib, issues, source, parts, run_id), encoding="utf-8")
    return lib, issues, run_id


def build_report(lib: Library, issues: Issues, source: Path, parts: tuple[str, ...], run_id: str) -> str:
    out = [
        "# Library build report",
        "",
        f"Built {date.today().isoformat()} from `{source}` (parts: {', '.join(parts)}). AI calls are in trace `{run_id}`.",
        "",
        f"**{len(lib.people)} people · {len(lib.projects)} projects · {len(lib.methods)} method notes.** "
        "Every card is `approved: false` until a person checks it.",
        "",
        "## Sources read",
        "",
        *[f"- `{f}`" for f in (PROJECTS_FILE, REFERENCES_FILE, PEOPLE_SHORT_FILE, PEOPLE_LONG_FILE, f"{METHODS_DIR}/*.docx")],
        "",
        "Nothing else in the folder was opened. Deliberately not used: the Vendor Registration Master, the Aug 2026 Team Bios",
        "Appendix B (superseded), individual résumés (not yet reviewed against the masters), sample reports, and the",
        'project master\'s "limited evidence" and "historical candidates" sections.',
        "",
        "## Problems found by the code checks",
        "",
    ]
    if not issues.by_card:
        out.append("None.")
    for card, problems in sorted(issues.by_card.items()):
        out.append(f"- **{card}**")
        out += [f"  - {p}" for p in problems]
    out += ["", "## What people need to supply", ""]
    out.append(f"- Fees: {sum(1 for j in lib.projects if j.fee_usd is None)} of {len(lib.projects)} projects")
    out.append(f"- Hours: {sum(1 for j in lib.projects if j.hours is None)} of {len(lib.projects)} projects")
    no_ref = sum(1 for j in lib.projects if j.reference is None)
    no_consent = sum(1 for j in lib.projects if j.reference and j.reference.consent_date is None)
    out.append(f"- References: {no_ref} projects have no contact; {no_consent} have a contact who hasn't confirmed")
    out.append(f"- Start month: {sum(1 for j in lib.projects if j.start is None)} projects")
    no_emp = sum(1 for p in lib.people if p.employment is None)
    out.append(f"- Employment type and location: {no_emp} of {len(lib.people)} people")
    out.append(f"- Planned hours per person (default_hours): {sum(1 for p in lib.people if not p.default_hours)} people")
    out += ["", "## To confirm, card by card", ""]
    for p in lib.people:
        if p.to_confirm:
            out.append(f"- **{p.id} {p.name}**: " + "; ".join(p.to_confirm))
    for j in lib.projects:
        if j.to_confirm:
            out.append(f"- **{j.id} {j.client}**: " + "; ".join(j.to_confirm))
    return "\n".join(out) + "\n"
