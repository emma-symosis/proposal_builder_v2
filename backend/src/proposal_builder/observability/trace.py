"""Pipeline trace recorder — the v2 counterpart of v1's `lib/trace.ts`, same folder layout:

    <traces_dir>/<run_id>/run.json          run metadata (label, git commit, created)
    <traces_dir>/<run_id>/events.jsonl      timeline, one JSON object per line
    <traces_dir>/<run_id>/stages/*.json     full output of each stage
    <traces_dir>/<run_id>/llm-calls/*.json  exact request + response of every Claude call
    <traces_dir>/<run_id>/REPORT.md         readable summary (rebuilt when the run ends)
    <traces_dir>/<run_id>/metrics.json      headline numbers, v1-compatible names

The active run is held in a context variable, so code several calls deep can record into
the right folder without passing ids around. Outside a run every function is a no-op.
Recording never breaks the pipeline: write failures are logged once and swallowed.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import secrets
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

TRACE_VERSION = 2  # v1 traces are version 1; metrics keys stay compatible.

Level = Literal["info", "warn", "error"]

log = logging.getLogger(__name__)
_warned = False


@dataclass(frozen=True)
class TraceRun:
    run_id: str
    dir: Path


_current: contextvars.ContextVar[TraceRun | None] = contextvars.ContextVar("trace_run", default=None)


def current_run() -> TraceRun | None:
    return _current.get()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + "-" + secrets.token_hex(2)


def _slug(s: str) -> str:
    out = "".join(c if c.isalnum() or c == "-" else "-" for c in s).strip("-")
    return out[:60] or "x"


def _safe(fn: Any) -> None:
    global _warned
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 — tracing must never break the pipeline
        if not _warned:
            _warned = True
            log.error("Failed to write pipeline trace (further failures suppressed): %s", exc)


def to_jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {k: to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "__dict__"):  # SDK objects that aren't Pydantic, simple namespaces, etc.
        return {k: to_jsonable(v) for k, v in vars(value).items() if not k.startswith("_")}
    return str(value)


def _git_commit(start: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=start,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


@contextlib.contextmanager
def trace_run(
    run_id: str, traces_dir: Path, *, label: str, enabled: bool = True, meta: dict[str, Any] | None = None
) -> Iterator[TraceRun | None]:
    """Binds a trace folder to everything executed inside the `with` block."""
    if not enabled:
        yield None
        return
    run = TraceRun(run_id=run_id, dir=traces_dir / _slug(run_id))

    def _init() -> None:
        (run.dir / "stages").mkdir(parents=True, exist_ok=True)
        (run.dir / "llm-calls").mkdir(parents=True, exist_ok=True)
        run_file = run.dir / "run.json"
        if not run_file.exists():
            run_file.write_text(
                json.dumps(
                    {
                        "traceVersion": TRACE_VERSION,
                        "runId": run_id,
                        "createdAt": _now(),
                        "pipelineLabel": label,
                        "gitCommit": _git_commit(traces_dir.parent),
                        **(meta or {}),
                    },
                    indent=2,
                )
            )

    _safe(_init)
    token = _current.set(run)
    try:
        trace_event("run", "start", label=label)
        yield run
        trace_event("run", "end", ok=True)
    except BaseException as exc:
        trace_event("run", "end", level="error", ok=False, error=str(exc))
        raise
    finally:
        _current.reset(token)
        from proposal_builder.observability.report import write_report  # local: avoids import cycle

        _safe(lambda: write_report(run.dir))


def trace_event(stage: str, event: str, *, level: Level = "info", **data: Any) -> None:
    """Appends one line to events.jsonl. Use level='warn'/'error' for anything that silently
    degrades output — those are collected into the report's Warnings list."""
    run = _current.get()
    if run is None:
        return
    line = {"ts": _now(), "stage": stage, "event": event, "level": level, **to_jsonable(data)}
    _safe(lambda: (run.dir / "events.jsonl").open("a", encoding="utf-8").write(json.dumps(line) + "\n"))


def trace_stage(stage: str, data: Any, **summary: Any) -> None:
    """Saves the full output of a stage and logs an event pointing at it. `summary` values
    are copied into the event so the report can show headline numbers per stage."""
    run = _current.get()
    if run is None:
        return
    name = f"{_stamp()}_{_slug(stage)}.json"

    def _write() -> None:
        payload = {"stage": stage, "ts": _now(), "data": to_jsonable(data)}
        (run.dir / "stages" / name).write_text(json.dumps(payload, indent=2))

    _safe(_write)
    trace_event(stage, "snapshot", file=f"stages/{name}", **summary)


def record_llm_call(
    *,
    step: str,
    request: dict[str, Any],
    response: Any | None,
    error: BaseException | None,
    ms: int,
    meta: dict[str, Any] | None = None,
) -> None:
    """Records one Claude call and raises warnings for failures that would otherwise be
    easy to miss: the answer was cut off (max_tokens), refused, or served by a fallback."""
    run = _current.get()
    if run is None:
        return
    meta = meta or {}
    name = f"{_stamp()}_{_slug(step)}" + (f"_{_slug(str(meta['item']))}" if "item" in meta else "") + ".json"

    stop_reason = getattr(response, "stop_reason", None)
    usage = getattr(response, "usage", None)
    usage_json = to_jsonable(usage) if usage is not None else None
    iterations = (usage_json or {}).get("iterations") or []
    fallback_used = any(isinstance(it, dict) and it.get("type") == "fallback_message" for it in iterations)

    def _write() -> None:
        (run.dir / "llm-calls" / name).write_text(
            json.dumps(
                {
                    "step": step,
                    "ts": _now(),
                    "ms": ms,
                    "meta": to_jsonable(meta),
                    "request": to_jsonable(request),
                    "response": None
                    if response is None
                    else {
                        "id": getattr(response, "id", None),
                        "model": getattr(response, "model", None),
                        "stop_reason": stop_reason,
                        "stop_details": to_jsonable(getattr(response, "stop_details", None)),
                        "usage": usage_json,
                        "content": to_jsonable(getattr(response, "content", None)),
                    },
                    "error": None if error is None else f"{type(error).__name__}: {error}",
                },
                indent=2,
                default=str,
            )
        )

    _safe(_write)
    level: Level = (
        "error" if error is not None or stop_reason in ("refusal", "max_tokens") else ("warn" if fallback_used else "info")
    )
    trace_event(
        step,
        "llm-call",
        level=level,
        file=f"llm-calls/{name}",
        **to_jsonable(meta),
        model=request.get("model"),
        maxTokens=request.get("max_tokens"),
        ms=ms,
        stopReason=stop_reason,
        inputTokens=(usage_json or {}).get("input_tokens"),
        outputTokens=(usage_json or {}).get("output_tokens"),
        cacheReadTokens=(usage_json or {}).get("cache_read_input_tokens"),
        truncated=stop_reason == "max_tokens",
        refused=stop_reason == "refusal",
        fallbackUsed=fallback_used,
        error=None if error is None else f"{type(error).__name__}: {error}",
    )
