"""Problems during a run, in plain words — for REPORT.md, the web app's status (shown as
toasts) and the command line. Read from the trace's events, so a run's problems can be
listed at any time, including after a server restart.

Three levels:
- `failed`: something couldn't be done (a step, a section, a rewrite) even after retries;
- `warning`: an AI call failed or came back empty, and the run carried on without it;
- `retried`: a call failed for a temporary reason and was tried again (no action needed).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

ProblemLevel = Literal["failed", "warning", "retried"]

STEP_WORDS = {
    "ingest": "Reading the RFP files",
    "solicitation_map": "Reading the whole RFP",
    "map_review": "Checking the requirements against the RFP",
    "qualify": "Checking whether to bid",
    "outline": "Designing the outline",
    "plan_review": "Reviewing the outline and picking the team",
    "plan": "Planning",
    "draft": "Writing",
    "fill_facts": "Filling in facts",
    "verify": "Checking and reviewing",
    "export": "Producing the Word file and to-do list",
    # AI calls are recorded under the model-settings name of the step that made them.
    "draft_section": "Writing",
    "proposal_brief": "Writing the shared brief",
    "review": "Reviewing",
    "proposal_review": "Reading the whole proposal",
}


class Problem(BaseModel):
    id: str  # stable, so a screen shows each problem once
    ts: str
    level: ProblemLevel
    text: str


def _what(e: dict[str, Any]) -> str:
    stage = str(e.get("stage", ""))
    step = STEP_WORDS.get(stage, stage)
    where = e.get("section") or e.get("item") or ""
    return f"{step} — {where}" if where else step


def describe(e: dict[str, Any]) -> tuple[ProblemLevel, str] | None:
    ev = e.get("event", "")
    if ev == "ai-retry":
        return "retried", f"{_what(e)}: {e.get('reason', '')} Trying again ({e.get('retry')} of {e.get('of')})."
    if ev == "ai-gave-up":
        return "failed", f"{_what(e)}: gave up after {e.get('tries')} tries. {e.get('reason', '')}"
    if ev == "section-failed":
        return "failed", f"Couldn't write section {e.get('section', '')}: {e.get('reason', '')}"
    if ev == "step-failed":
        return "failed", f"{STEP_WORDS.get(e.get('step', ''), e.get('step', ''))} stopped: {e.get('reason', '')}"
    if ev == "rewrite-failed":
        return (
            "warning",
            f"Couldn't rewrite {e.get('section', '')} after the review ({e.get('reason', '')}); the earlier draft is kept.",
        )
    if ev == "brief-failed":
        return "warning", "The shared brief couldn't be written; sections were written without it."
    if ev == "empty-answer":
        return "warning", (
            f"The plan reviewer picked no {' and no '.join(e.get('missing', []))}: the keyword rule's picks are used — "
            "check them at the plan approval."
        )
    return None


def problems_from(events: list[dict[str, Any]]) -> list[Problem]:
    out = []
    for n, e in enumerate(events):
        found = describe(e)
        if found:
            level, text = found
            out.append(Problem(id=f"{e.get('ts', '')}-{e.get('event', '')}-{n}", ts=e.get("ts", ""), level=level, text=text))
    return out
