"""Runs the pipeline steps in order and records the whole run as one trace.

Three steps end at a **gate** where people decide before any more money is spent:
- after Step 2: approving what the RFP asks for (requirements, deadline, scoring);
- after Step 3: the bid decision (go / no_go / hold);
- after Step 4: approving the plan (and optionally changing picks and hours).

Decisions are written in the run's `approvals.yaml`. A run stops at a gate that hasn't
been signed and says so; after editing the file, `pipeline run --resume <run-id>` picks up
where it stopped — finished steps are read back from the trace, not re-run (and not
re-paid). The plan (no AI) is always rebuilt on resume so changes made at its approval
apply; if that changes the plan, later steps are redone. `--approve-all` signs every gate
automatically for test runs, and says so in the trace.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from proposal_builder.config.business import BusinessConfig, load_business_config
from proposal_builder.config.settings import Settings
from proposal_builder.llm import describe_failure
from proposal_builder.observability.trace import new_run_id, trace_event, trace_run
from proposal_builder.pipeline.base import PipelineContext, Stage
from proposal_builder.pipeline.stages.draft import DraftStage
from proposal_builder.pipeline.stages.export import ExportStage
from proposal_builder.pipeline.stages.fill_facts import FillFactsStage
from proposal_builder.pipeline.stages.ingest import IngestStage
from proposal_builder.pipeline.stages.outline import OutlineStage
from proposal_builder.pipeline.stages.plan import PlanStage
from proposal_builder.pipeline.stages.plan_review import PlanReviewStage
from proposal_builder.pipeline.stages.qualify import QualifyStage
from proposal_builder.pipeline.stages.solicitation_map import SolicitationMapStage
from proposal_builder.pipeline.stages.verify import VerifyStage


@dataclass(frozen=True)
class PlannedStep:
    name: str
    title: str
    stage: Stage | None  # None = not built yet
    gate: str | None = None  # a decision people make after this step


PLANNED_STEPS: list[PlannedStep] = [
    PlannedStep("ingest", "1. Read the RFP files (keep numbering and tables; newest wins)", IngestStage()),
    PlannedStep(
        "solicitation_map",
        "2. Read the whole RFP → requirements, outline, rules, scoring; a second reader checks it",
        SolicitationMapStage(),
        gate="requirements",
    ),
    PlannedStep("qualify", "3. Should we apply? Go / No-Go / Hold memo", QualifyStage(), gate="bid_decision"),
    PlannedStep("outline", "4a. Design the outline: the RFP's required structure inside the house template", OutlineStage()),
    PlannedStep("plan_review", "4b. AI review of the outline; pick the team and past projects", PlanReviewStage()),
    PlannedStep("plan", "4c. Plan: a subsection per project and person, word budgets, package list", PlanStage(), gate="plan"),
    PlannedStep("draft", "5. Write each section with {{placeholders}} for facts", DraftStage()),
    PlannedStep("fill_facts", "6. Fill placeholders from the fact sheet and library; add up hours", FillFactsStage()),
    PlannedStep("verify", "7. Checks + separate reviewer → requirements checklist", VerifyStage()),
    PlannedStep("export", "8. Client proposal (Word + PDF) + team to-do list", ExportStage()),
]
AFTER_PLAN = ["draft", "fill_facts", "verify", "export"]

APPROVALS_FILE = "approvals.yaml"
APPROVALS_HELP = """\
# Decisions people make during this run. Edit, save, then continue with:
#     uv run pipeline run --resume {run_id}
#
# requirements.approved: true once the requirements, deadline and scoring look right (Step 2: REPORT.md);
#     add anything wrong or missing in requirements.notes
# bid_decision.decision: go | no_go | hold | pending   (Step 3 memo: see REPORT.md)
# plan.approved: true once the outline, budgets, team and references look right (Step 4: REPORT.md)
# plan.projects / plan.staff_hours: optional changes; the plan is rebuilt with them, e.g.
#     projects: [j01, j02, j03]
#     staff_hours: {{p01: 120, p02: 100}}
"""


def _empty_approvals() -> dict[str, Any]:
    return {
        "requirements": {"approved": False, "by": "", "notes": ""},
        "bid_decision": {"decision": "pending", "by": "", "notes": ""},
        "plan": {"approved": False, "by": "", "projects": [], "staff_hours": {}},
    }


def load_approvals(run_dir: Path) -> dict[str, Any]:
    path = run_dir / APPROVALS_FILE
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    base = _empty_approvals()
    for k, v in (data or {}).items():
        if isinstance(v, dict) and k in base:
            base[k].update(v)
    if data and "requirements" not in data:
        # A run started before the requirements check existed carries on as before.
        base["requirements"].update(approved=True, by="(run started before this check existed)")
    return base


def save_approvals(run_dir: Path, run_id: str, approvals: dict[str, Any]) -> None:
    text = APPROVALS_HELP.format(run_id=run_id) + "\n" + yaml.safe_dump(approvals, sort_keys=False)
    (run_dir / APPROVALS_FILE).write_text(text, encoding="utf-8")


def load_saved_outputs(run_dir: Path) -> dict[str, Any]:
    """Finished steps' outputs, read back from the trace's stage snapshots (in order, up to
    the first step that has none)."""
    out: dict[str, Any] = {}
    for step in PLANNED_STEPS:
        if step.stage is None:
            break
        snaps = sorted((run_dir / "stages").glob(f"*_{step.name.replace('_', '-')}.json"))
        if not snaps:
            break
        data = json.loads(snaps[-1].read_text(encoding="utf-8"))["data"]
        out[step.name] = step.stage.output_model.model_validate(data)
    return out


@dataclass
class RunResult:
    run_id: str
    trace_dir: Path | None
    completed: list[str]
    stopped_at: str | None
    outputs: dict[str, Any]
    waiting_for: str | None = None
    message: str = ""
    reused: list[str] = field(default_factory=list)


def run_pipeline(
    input_dir: Path | None,
    settings: Settings,
    *,
    config: BusinessConfig | None = None,
    run_id: str | None = None,
    llm_client: Any | None = None,
    until: str | None = None,
    resume: bool = False,
    approve_all: bool = False,
    held_out: set[str] | None = None,
) -> RunResult:
    """Runs every built step in order (or up to and including `until`), stopping at an
    unsigned gate. With `resume=True`, `run_id` names the run to continue."""
    config = config or load_business_config(settings.config_dir)
    run_id = run_id or new_run_id()
    run_dir = settings.traces_dir / run_id
    saved: dict[str, Any] = {}
    if resume:
        if not (run_dir / "run.json").exists():
            raise FileNotFoundError(f"No run '{run_id}' in {settings.traces_dir}")
        meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        input_dir = input_dir or Path(meta.get("input", "."))
        if held_out is None:
            held_out = set(meta.get("held_out", []))
        saved = load_saved_outputs(run_dir)
    if input_dir is None:
        raise ValueError("input_dir is required for a new run")

    ctx = PipelineContext(
        run_id=run_id, input_dir=input_dir, settings=settings, config=config, llm_client=llm_client, held_out=held_out or set()
    )
    approvals = load_approvals(run_dir)
    plan_changes = approvals["plan"]
    ctx.overrides = {k: plan_changes[k] for k in ("projects", "staff_hours") if plan_changes.get(k)}
    result = RunResult(run_id=run_id, trace_dir=None, completed=[], stopped_at=None, outputs=ctx.outputs)

    with trace_run(
        run_id,
        settings.traces_dir,
        label=settings.pipeline_label,
        enabled=settings.trace_enabled,
        meta={
            "input": str(input_dir),
            "held_out": sorted(ctx.held_out),
            "library": str(settings.library_dir),
            "allow_unapproved_library": settings.allow_unapproved_library,
        },
    ) as run:
        result.trace_dir = run.dir if run else None
        if resume:
            trace_event("run", "resumed", steps_saved=list(saved))
        elif config.facts.problems():
            trace_event("config", "fact-sheet-problems", level="warn", problems=config.facts.problems())

        for i, step in enumerate(PLANNED_STEPS):
            if step.stage is None:
                result.stopped_at = step.name
                for later in PLANNED_STEPS[i:]:
                    trace_event(later.name, "not-built-yet", title=later.title)
                break
            if step.name in saved and step.name != "plan":
                ctx.outputs[step.name] = saved[step.name]
                result.reused.append(step.name)
            else:
                try:
                    ctx.outputs[step.name] = step.stage.run(ctx)
                except Exception as exc:
                    # Finished steps are saved; resuming starts again from this one.
                    trace_event("run", "step-failed", level="error", step=step.name, reason=describe_failure(exc))
                    raise
                if step.name == "plan" and "plan" in saved and saved["plan"] != ctx.outputs["plan"]:
                    # The approval changed the plan: anything written from the old plan is stale.
                    stale = [s for s in AFTER_PLAN if s in saved]
                    for s in stale:
                        saved.pop(s)
                    if stale:
                        trace_event("run", "plan-changed-redoing-later-steps", steps=stale)
            result.completed.append(step.name)
            if until and step.name == until:
                break
            if step.gate:
                stop = _gate(step.gate, ctx, approvals, approve_all)
                if run:
                    save_approvals(run.dir, run_id, approvals)
                if stop:
                    result.waiting_for, result.message = step.gate, stop
                    result.stopped_at = PLANNED_STEPS[i + 1].name if i + 1 < len(PLANNED_STEPS) else None
                    trace_event("run", "waiting-for-people", gate=step.gate, message=stop)
                    break
    return result


def _gate(gate: str, ctx: PipelineContext, approvals: dict[str, Any], approve_all: bool) -> str | None:
    """Returns why the run must stop here, or None to continue."""
    if gate == "requirements":
        a = approvals["requirements"]
        if approve_all and not a.get("approved"):
            a.update(approved=True, by="auto (--approve-all test run)")
        trace_event(
            "gate", "requirements-approval", approved=bool(a.get("approved")), by=a.get("by", ""), notes=a.get("notes", "")
        )
        if not a.get("approved"):
            return (
                "Requirements check needed: review the requirements, deadline and scoring in REPORT.md (Step 2), "
                "then set requirements.approved: true."
            )
        return None
    if gate == "bid_decision":
        rec = ctx.outputs["qualify"].recommendation
        a = approvals["bid_decision"]
        if approve_all and a["decision"] == "pending":
            # Test runs carry on through "hold" so the writing steps can be tested; never through "no-go".
            a.update(
                decision="go" if rec in ("go", "hold") else "no_go",
                by="auto (--approve-all test run)",
                notes=f"recommendation was {rec}",
            )
        decision = a["decision"]
        trace_event("gate", "bid-decision", decision=decision, by=a.get("by", ""), recommendation=rec)
        if decision == "pending":
            return f"Bid decision needed (recommendation: {rec.replace('_', '-')}). Set bid_decision.decision in approvals.yaml."
        if decision != "go":
            return f"Stopped: the bid decision is '{decision}'."
        return None
    if gate == "plan":
        a = approvals["plan"]
        if approve_all and not a.get("approved"):
            a.update(approved=True, by="auto (--approve-all test run)")
        trace_event("gate", "plan-approval", approved=bool(a.get("approved")), by=a.get("by", ""), changes=ctx.overrides)
        if not a.get("approved"):
            return (
                "Plan approval needed: check the outline, budgets, team and references in REPORT.md, "
                "then set plan.approved: true."
            )
        return None
    return None
