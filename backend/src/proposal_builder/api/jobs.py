"""Runs the pipeline in the background for the web app, and reports each run's status.

A run takes minutes, so the browser doesn't wait on one long request: `POST /runs`
starts a background thread and returns at once; the screen asks for the status every few
seconds. Each run gets a folder `data/runs/<run-id>/` holding the uploaded RFP files and
`status.json`, so status survives a server restart. A run that was in progress when the
server stopped shows as "interrupted" and can be resumed — finished steps aren't redone.

This is deliberately simple (threads in one server process), which is enough for a small
team on one Azure instance. Moving to a job queue later wouldn't change the API.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from proposal_builder.config.settings import Settings
from proposal_builder.llm import describe_failure
from proposal_builder.observability.problems import STEP_WORDS, Problem, describe, problems_from
from proposal_builder.pipeline.runner import PLANNED_STEPS, run_pipeline

RunState = Literal["running", "waiting", "stopped", "done", "failed", "interrupted"]
STEP_NAMES = [s.name for s in PLANNED_STEPS]
ALLOWED_UPLOADS = {".pdf", ".docx", ".doc", ".txt", ".md", ".xlsx", ".xls"}


class RunStatus(BaseModel):
    run_id: str
    label: str = ""
    state: RunState
    waiting_for: str | None = None
    message: str = ""
    completed: list[str] = []
    current_step: str | None = None
    started_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    files: list[str] = []
    error: str = ""  # in plain words, for people (shown as a toast)
    error_detail: str = ""  # the technical error, for whoever looks into it
    # Filled from the run's outputs when available, for lists and headers.
    client_name: str = ""
    solicitation: str = ""
    deadline: str = ""
    recommendation: str = ""
    test_library: bool = False
    cost_usd: float = 0.0
    activity: list[str] = []
    problems: list[Problem] = []  # failures and warnings during the run, in plain words (toasts)


class RunBusyError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def safe_filename(name: str) -> str:
    """Just the file's own name, with anything unusual replaced — never a path."""
    base = Path(name.replace("\\", "/")).name
    cleaned = re.sub(r"[^A-Za-z0-9 ._()&,'-]", "_", base).strip(" .")
    return cleaned[:150] or "file"


class RunJobs:
    def __init__(self, settings: Settings, *, llm_client: Any | None = None) -> None:
        self.settings = settings
        self.llm_client = llm_client  # injectable for tests
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    # ── folders ──────────────────────────────────────────────────────────────────────

    def run_dir(self, run_id: str) -> Path:
        return self.settings.data_dir / "runs" / run_id

    def upload_dir(self, run_id: str) -> Path:
        return self.run_dir(run_id) / "rfp"

    def trace_dir(self, run_id: str) -> Path:
        return self.settings.traces_dir / run_id

    def output_dir(self, run_id: str) -> Path:
        return self.settings.data_dir / "output" / run_id

    def exists(self, run_id: str) -> bool:
        return bool(re.fullmatch(r"[A-Za-z0-9-]{1,80}", run_id)) and (self.run_dir(run_id) / "status.json").exists()

    # ── status ───────────────────────────────────────────────────────────────────────

    def _read(self, run_id: str) -> dict[str, Any]:
        return json.loads((self.run_dir(run_id) / "status.json").read_text(encoding="utf-8"))

    def _write(self, run_id: str, /, **fields: Any) -> None:
        path = self.run_dir(run_id) / "status.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.update(fields, updated_at=_now())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def status(self, run_id: str) -> RunStatus:
        data = self._read(run_id)
        if data.get("state") == "running" and not self.is_running(run_id):
            data["state"] = "interrupted"
            data["message"] = "The server stopped while this run was in progress. Resume to carry on from the last finished step."
        st = RunStatus.model_validate({k: v for k, v in data.items() if k in RunStatus.model_fields})
        self._enrich(st)
        return st

    def list(self) -> list[RunStatus]:
        root = self.settings.data_dir / "runs"
        if not root.exists():
            return []
        out = [self.status(p.name) for p in root.iterdir() if (p / "status.json").exists()]
        return sorted(out, key=lambda s: s.created_at, reverse=True)

    def is_running(self, run_id: str) -> bool:
        t = self._threads.get(run_id)
        return bool(t and t.is_alive())

    def _enrich(self, st: RunStatus) -> None:
        """Adds what the screens show at a glance, read from the run's trace."""
        trace = self.trace_dir(st.run_id)
        events_file = trace / "events.jsonl"
        if events_file.exists():
            events = [json.loads(line) for line in events_file.read_text(encoding="utf-8").splitlines() if line.strip()]
            st.cost_usd = round(sum(e.get("estimated_cost_usd") or 0 for e in events if e.get("event") == "llm-call"), 2)
            if st.state == "running":
                # The step being worked on = the first one that hasn't saved its output yet.
                finished = {e["stage"] for e in events if e.get("event") == "snapshot"}
                st.current_step = next((s for s in STEP_NAMES if s not in finished), STEP_NAMES[-1])
                st.completed = [s for s in STEP_NAMES if s in finished]
            st.activity = [line for line in (_describe(e) for e in events[-60:]) if line][-12:]
            st.problems = [p for p in problems_from(events) if p.level != "retried"]
        smap = latest_step_output(trace, "solicitation_map")
        if smap:
            m = smap.get("map", {})
            st.client_name = m.get("client_name", "") or st.client_name
            st.solicitation = " ".join(x for x in [m.get("solicitation_number", ""), m.get("solicitation_title", "")] if x)
            st.deadline = m.get("rules", {}).get("deadline", "")
        memo = latest_step_output(trace, "qualify")
        if memo:
            st.recommendation = memo.get("recommendation", "")
            st.test_library = bool(memo.get("library_is_test_data"))

    # ── starting and resuming ────────────────────────────────────────────────────────

    def create(self, run_id: str, files: list[tuple[str, bytes]], *, label: str, user: str) -> RunStatus:
        up = self.upload_dir(run_id)
        up.mkdir(parents=True, exist_ok=True)
        names = []
        for name, content in files:
            safe = safe_filename(name)
            (up / safe).write_bytes(content)
            names.append(safe)
        self._write(
            run_id,
            run_id=run_id,
            label=label,
            state="running",
            started_by=user,
            created_at=_now(),
            files=names,
            waiting_for=None,
            message="",
            completed=[],
            error="",
        )
        self._start(run_id, resume=False, approve_all=False)
        return self.status(run_id)

    def resume(self, run_id: str, *, user: str = "") -> RunStatus:
        self._write(
            run_id,
            state="running",
            waiting_for=None,
            message="",
            error="",
            error_detail="",
            **({"resumed_by": user} if user else {}),
        )
        self._start(run_id, resume=True, approve_all=False)
        return self.status(run_id)

    def _start(self, run_id: str, *, resume: bool, approve_all: bool) -> None:
        with self._lock:
            if self.is_running(run_id):
                raise RunBusyError(run_id)
            t = threading.Thread(target=self._work, args=(run_id, resume, approve_all), name=f"run-{run_id}", daemon=True)
            self._threads[run_id] = t
            t.start()

    def _work(self, run_id: str, resume: bool, approve_all: bool) -> None:
        settings = self.settings.model_copy(update={"trace_enabled": True})  # resuming needs the trace
        try:
            result = run_pipeline(
                None if resume else self.upload_dir(run_id),
                settings,
                run_id=run_id,
                resume=resume,
                approve_all=approve_all,
                llm_client=self.llm_client,
            )
        except Exception as exc:  # noqa: BLE001 — shown on screen, recorded, and resumable
            self._write(run_id, state="failed", error=failure_message(exc), error_detail=f"{type(exc).__name__}: {exc}")
            return
        if result.waiting_for:
            state = "stopped" if result.message.startswith("Stopped") else "waiting"
        else:
            state = "done" if "export" in result.completed else "stopped"
        self._write(run_id, state=state, waiting_for=result.waiting_for, message=result.message, completed=result.completed)

    def wait(self, run_id: str, timeout: float = 30) -> None:
        """Tests only: block until the run's background work finishes."""
        t = self._threads.get(run_id)
        if t:
            t.join(timeout)


def latest_step_output(trace_dir: Path, step: str) -> dict[str, Any] | None:
    snaps = sorted((trace_dir / "stages").glob(f"*_{step.replace('_', '-')}.json")) if trace_dir.exists() else []
    if not snaps:
        return None
    return json.loads(snaps[-1].read_text(encoding="utf-8"))["data"]


_STEP_WORDS = STEP_WORDS


def _describe(e: dict[str, Any]) -> str:
    """One plain line per meaningful event, for the progress panel."""
    stage, ev = e.get("stage", ""), e.get("event", "")
    if ev == "snapshot" and stage in _STEP_WORDS:
        return f"✓ {_STEP_WORDS[stage]} — done"
    found = describe(e)
    if found:
        level, text = found
        return f"{'↻' if level == 'retried' else '⛔' if level == 'failed' else '⚠'} {text}"
    if ev == "llm-call":
        what = e.get("section") or e.get("item") or ""
        return f"{'⚠ ' if e.get('level') == 'error' else ''}AI: {_STEP_WORDS.get(stage, stage)}{f' — {what}' if what else ''}"
    if ev == "waiting-for-people":
        return "⏸ Waiting for a decision"
    if ev == "rewrote-sections":
        return f"↻ Rewrote after review: {', '.join(e.get('sections', []))}"
    if e.get("level") == "error":
        return f"⚠ {stage}: {ev}"
    return ""


def failure_message(exc: BaseException) -> str:
    """What a person sees when a run stops on an error."""
    return f"{describe_failure(exc)} Finished steps are kept — press Resume to carry on from where it stopped."
