"""Loading, checking and searching the company library (see library/README.md)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from proposal_builder.models.library import ExampleSection, Library, WorkTypes


def load_library(library_dir: Path) -> Library:
    path = library_dir / "library.yaml"
    if not path.exists():
        raise FileNotFoundError(f"No library.yaml in {library_dir} — see library/README.md.")
    lib = Library.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    lib.examples += load_examples(library_dir / "examples")
    seen: set[str] = set()
    for e in lib.examples:
        if e.id in seen:
            raise ValueError(f"Two example sections share the id '{e.id}' in {library_dir} — ids must be unique.")
        seen.add(e.id)
    return lib


def load_examples(folder: Path) -> list[ExampleSection]:
    """Example sections kept as their own files (`examples/*.yaml`), one example or a list per file.
    They live outside library.yaml because rebuilding the library rewrites that file."""
    if not folder.is_dir():
        return []
    out: list[ExampleSection] = []
    for f in sorted(folder.glob("*.yaml")):
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        for item in data if isinstance(data, list) else [data]:
            out.append(ExampleSection.model_validate(item))
    return out


UNAPPROVED_REASON = "real library cards not yet approved by the team"


def allow_unapproved(lib: Library) -> Library:
    """A copy of the library in which people, projects and standard sections count as approved, marked so every
    output says it is test output. Sample reports keep their own release approval."""
    if lib.is_test_data:
        return lib
    out = lib.model_copy(deep=True)
    for p in out.people:
        p.approved = True
    for j in out.projects:
        j.approved = True
    for x in out.standard_sections:
        x.approved = True
    out.is_test_data, out.test_reason = True, UNAPPROVED_REASON
    return out


def load_work_types(config_dir: Path) -> WorkTypes:
    return WorkTypes.model_validate(yaml.safe_load((config_dir / "work_types.yaml").read_text(encoding="utf-8")))


def library_problems(lib: Library, work_types: WorkTypes, today: date | None = None) -> list[str]:
    """Everything a person should fix before the library is trusted."""
    today = today or date.today()
    known = set(work_types.work_types)
    out: list[str] = []
    if lib.is_test_data:
        out.append("This is the FICTIONAL test library — proposals built from it are test output only.")
    for p in lib.people:
        if not p.approved:
            out.append(f"person {p.id} ({p.name}): not approved")
        missing = [
            f
            for f, v in (("employment type", p.employment), ("location", p.location), ("years of experience", p.years_experience))
            if v in (None, "")
        ]
        if missing:
            out.append(f"person {p.id} ({p.name}): no {', '.join(missing)}")
        out += [f"person {p.id} ({p.name}): confirm {c}" for c in p.to_confirm]
        out += [f"person {p.id}: unknown work type '{w}'" for w in p.work_types if w not in known]
    for j in lib.projects:
        if not j.approved:
            out.append(f"project {j.id} ({j.client}): not approved")
        if j.fee_usd is None:
            out.append(f"project {j.id} ({j.client}): no fee")
        if j.hours is None:
            out.append(f"project {j.id} ({j.client}): no hours")
        if j.start is None:
            out.append(f"project {j.id} ({j.client}): no start month" + (f" (source says '{j.period}')" if j.period else ""))
        if not j.delivered_by:
            out.append(f"project {j.id} ({j.client}): contracting entity not confirmed")
        out += [f"project {j.id} ({j.client}): confirm {c}" for c in j.to_confirm]
        if j.reference is None:
            out.append(f"project {j.id} ({j.client}): no reference contact")
        elif j.reference.consent_date is None:
            out.append(f"project {j.id} ({j.client}): reference has not agreed to be contacted")
        out += [f"project {j.id}: unknown work type '{w}'" for w in j.work_types if w not in known]
    out += [f"method {m.id}: unknown work type '{m.work_type}'" for m in lib.methods if m.work_type not in known]
    out += [f"standard section {x.id} ({x.title}): not approved" for x in lib.standard_sections if not x.approved]
    if not lib.standard_sections:
        out.append("no standard sections (governance, quality, information protection…) — see library/README.md")
    covered = {m.work_type for m in lib.methods}
    out += [f"no method note for '{w.label}'" for k, w in work_types.work_types.items() if k not in covered]
    return out
