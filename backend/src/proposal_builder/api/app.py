"""HTTP API for the web app: `uv run uvicorn proposal_builder.api.app:app --reload`.

The screens (frontend/, Next.js) never call this directly from the browser. Their server
signs users in with Google (@symosis.com only, as in v1) and forwards requests here with
two headers: `x-pb-key` (a shared secret, `PB_API_KEY`) and `x-pb-user` (the signed-in
email, recorded on approvals). When `PB_API_KEY` isn't set — local development — any
caller is accepted, as v1 does when Google sign-in isn't configured.

Runs:
  POST /runs                         upload RFP files and start a run (returns at once)
  GET  /runs                         recent runs with their status
  GET  /runs/{id}                    status, progress lines, cost so far
  GET  /runs/{id}/steps/{step}       a finished step's full output (map, memo, plan, …)
  POST /runs/{id}/requirements-approval  confirm the requirements, deadline and scoring, then continue
  POST /runs/{id}/bid-decision       record go / hold / no_go, then continue
  POST /runs/{id}/plan-approval      approve the plan (optionally change picks and hours), then continue
  POST /runs/{id}/resume             carry on after a failure or interruption
  GET  /runs/{id}/files/{name}       download the proposal, to-do list, scorecard or report
  GET  /library                      the company library (cards and problems)
"""

from __future__ import annotations

import secrets
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from proposal_builder import __version__
from proposal_builder.api.jobs import ALLOWED_UPLOADS, STEP_NAMES, RunBusyError, RunJobs, RunStatus, latest_step_output
from proposal_builder.config import get_settings, load_business_config
from proposal_builder.observability.trace import new_run_id
from proposal_builder.pipeline.runner import PLANNED_STEPS, load_approvals, save_approvals

app = FastAPI(title="Symosis Proposal Builder v2", version=__version__)
_jobs: RunJobs | None = None


def jobs() -> RunJobs:
    global _jobs
    if _jobs is None:
        _jobs = RunJobs(get_settings())
    return _jobs


def set_jobs(j: RunJobs | None) -> None:
    """Tests only: use a job runner with a stand-in for Claude."""
    global _jobs
    _jobs = j


def user(x_pb_key: Annotated[str | None, Header()] = None, x_pb_user: Annotated[str | None, Header()] = None) -> str:
    """Who is calling. Requires the shared key when one is configured."""
    expected = get_settings().api_key
    if expected is not None and not (x_pb_key and secrets.compare_digest(x_pb_key, expected.get_secret_value())):
        raise HTTPException(status_code=401, detail="Not signed in")
    return x_pb_user or "local user"


User = Annotated[str, Depends(user)]


def _run_or_404(run_id: str) -> RunJobs:
    j = jobs()
    if not j.exists(run_id):
        raise HTTPException(status_code=404, detail=f"No run '{run_id}'")
    return j


# ── basics ──────────────────────────────────────────────────────────────────────────────


class Health(BaseModel):
    status: str
    version: str


class StepInfo(BaseModel):
    name: str
    title: str
    built: bool
    gate: str | None = None


class ConfigStatus(BaseModel):
    ok: bool
    fact_sheet_problems: list[str]
    models: dict[str, str]


@app.get("/health")
def health() -> Health:
    return Health(status="ok", version=__version__)


@app.get("/steps")
def steps() -> list[StepInfo]:
    return [StepInfo(name=s.name, title=s.title, built=s.stage is not None, gate=s.gate) for s in PLANNED_STEPS]


@app.get("/config/status")
def config_status(_: User) -> ConfigStatus:
    cfg = load_business_config(get_settings().config_dir)
    return ConfigStatus(
        ok=True,
        fact_sheet_problems=cfg.facts.problems(),
        models={name: cfg.pipeline.for_step(name).model for name in ["defaults", *cfg.pipeline.steps]},
    )


# ── runs ────────────────────────────────────────────────────────────────────────────────


@app.post("/runs")
async def start_run(who: User, files: Annotated[list[UploadFile], File()], label: Annotated[str, Form()] = "") -> RunStatus:
    settings = get_settings()
    limit = settings.max_upload_mb * 1024 * 1024
    received: list[tuple[str, bytes]] = []
    for f in files:
        name = f.filename or "file"
        suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if suffix not in ALLOWED_UPLOADS:
            raise HTTPException(status_code=400, detail=f"{name}: only PDF, Word, text or Excel files are accepted.")
        content = await f.read()
        if len(content) > limit:
            raise HTTPException(status_code=400, detail=f"{name} is larger than {settings.max_upload_mb} MB.")
        received.append((name, content))
    if not received:
        raise HTTPException(status_code=400, detail="Upload at least one RFP file.")
    return jobs().create(new_run_id(), received, label=label.strip()[:120], user=who)


@app.get("/runs")
def list_runs(_: User) -> list[RunStatus]:
    return jobs().list()


@app.get("/runs/{run_id}")
def get_run(run_id: str, _: User) -> RunStatus:
    return _run_or_404(run_id).status(run_id)


@app.get("/runs/{run_id}/steps/{step}")
def get_step(run_id: str, step: str, _: User) -> dict[str, Any]:
    j = _run_or_404(run_id)
    if step not in STEP_NAMES:
        raise HTTPException(status_code=404, detail=f"Unknown step '{step}'")
    data = latest_step_output(j.trace_dir(run_id), step)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Step '{step}' hasn't finished for this run")
    if step == "solicitation_map":
        data["checks"] = _recheck_quotes(j, run_id, data) or data["checks"]
    return data


def _recheck_quotes(j: RunJobs, run_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Step 2's checks, redone with the current checker (pure text comparison, no AI), so an older
    run doesn't keep showing warnings an improved check no longer raises."""
    from proposal_builder.models.rfp import IngestResult
    from proposal_builder.models.solicitation import SolicitationMap
    from proposal_builder.pipeline.stages.solicitation_map import check_map

    ingest = latest_step_output(j.trace_dir(run_id), "ingest")
    if ingest is None:
        return None
    try:
        return check_map(SolicitationMap.model_validate(data["map"]), IngestResult.model_validate(ingest)).model_dump()
    except Exception:  # noqa: BLE001 — an old or partial snapshot: show what was saved
        return None


class RequirementsApproval(BaseModel):
    notes: str = ""


class BidDecision(BaseModel):
    decision: Literal["go", "hold", "no_go"]
    notes: str = ""


class PlanApproval(BaseModel):
    projects: list[str] = []
    staff_hours: dict[str, int] = {}


def _continue(j: RunJobs, run_id: str, who: str) -> RunStatus:
    try:
        return j.resume(run_id, user=who)
    except RunBusyError as exc:
        raise HTTPException(status_code=409, detail="This run is already working.") from exc


@app.post("/runs/{run_id}/requirements-approval")
def requirements_approval(run_id: str, body: RequirementsApproval, who: User) -> RunStatus:
    j = _run_or_404(run_id)
    if j.status(run_id).waiting_for != "requirements":
        raise HTTPException(status_code=409, detail="This run isn't waiting for the requirements check.")
    approvals = load_approvals(j.trace_dir(run_id))
    approvals["requirements"].update(approved=True, by=who, notes=body.notes)
    save_approvals(j.trace_dir(run_id), run_id, approvals)
    return _continue(j, run_id, who)


@app.post("/runs/{run_id}/bid-decision")
def bid_decision(run_id: str, body: BidDecision, who: User) -> RunStatus:
    j = _run_or_404(run_id)
    if j.status(run_id).waiting_for != "bid_decision":
        raise HTTPException(status_code=409, detail="This run isn't waiting for a bid decision.")
    approvals = load_approvals(j.trace_dir(run_id))
    approvals["bid_decision"].update(decision=body.decision, by=who, notes=body.notes)
    save_approvals(j.trace_dir(run_id), run_id, approvals)
    return _continue(j, run_id, who)


@app.post("/runs/{run_id}/plan-approval")
def plan_approval(run_id: str, body: PlanApproval, who: User) -> RunStatus:
    j = _run_or_404(run_id)
    if j.status(run_id).waiting_for != "plan":
        raise HTTPException(status_code=409, detail="This run isn't waiting for plan approval.")
    if any(h < 0 or h > 5000 for h in body.staff_hours.values()):
        raise HTTPException(status_code=400, detail="Hours must be between 0 and 5,000.")
    approvals = load_approvals(j.trace_dir(run_id))
    approvals["plan"].update(
        approved=True, by=who, projects=body.projects, staff_hours={k: v for k, v in body.staff_hours.items() if v > 0}
    )
    save_approvals(j.trace_dir(run_id), run_id, approvals)
    return _continue(j, run_id, who)


@app.post("/runs/{run_id}/resume")
def resume(run_id: str, who: User) -> RunStatus:
    j = _run_or_404(run_id)
    if j.status(run_id).state not in ("failed", "interrupted"):
        raise HTTPException(status_code=409, detail="Only a failed or interrupted run can be resumed here.")
    return _continue(j, run_id, who)


# Downloadable files: name → (folder, path inside it, media type). Nothing else is served.
DOWNLOADS: dict[str, tuple[str, str, str]] = {
    "proposal.docx": ("output", "proposal.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "proposal.pdf": ("output", "proposal.pdf", "application/pdf"),
    "proposal.md": ("output", "proposal.md", "text/markdown"),
    "TODO.md": ("output", "TODO.md", "text/markdown"),
    "todo.json": ("output", "todo.json", "application/json"),
    "SCORECARD.md": ("output", "scorecard/SCORECARD.md", "text/markdown"),
    "REPORT.md": ("trace", "REPORT.md", "text/markdown"),
}


@app.get("/runs/{run_id}/files/{name}")
def download(run_id: str, name: str, _: User) -> FileResponse:
    j = _run_or_404(run_id)
    if name not in DOWNLOADS:
        raise HTTPException(status_code=404, detail="Unknown file")
    where, rel, media = DOWNLOADS[name]
    path = (j.output_dir(run_id) if where == "output" else j.trace_dir(run_id)) / rel
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{name} isn't ready yet")
    return FileResponse(path, media_type=media, filename=f"{run_id}-{name}")


# ── library ─────────────────────────────────────────────────────────────────────────────


@app.get("/library")
def library(_: User) -> dict[str, Any]:
    from proposal_builder.library import library_problems, load_library, load_work_types

    settings = get_settings()
    lib = load_library(settings.library_dir)
    wt = load_work_types(settings.config_dir)
    return {
        "source": lib.source,
        "is_test_data": lib.is_test_data,
        "work_types": {k: v.label for k, v in wt.work_types.items()},
        "problems": library_problems(lib, wt),
        "people": [p.model_dump(mode="json") for p in lib.people],
        "projects": [j.model_dump(mode="json") for j in lib.projects],
        "methods": [{"id": m.id, "title": m.title, "work_type": m.work_type} for m in lib.methods],
        "sample_reports": [r.model_dump(mode="json") for r in lib.sample_reports],
    }
