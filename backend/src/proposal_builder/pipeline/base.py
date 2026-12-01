"""Shared pieces for pipeline steps.

A step is a small object with a `name` and a `run(ctx)` method. It reads what earlier steps
left in `ctx.outputs`, does one job, records its output with `trace_stage`, and stores the
result under its own name in `ctx.outputs`. `output_model` lets a stopped run be resumed:
the saved output is read back into that model instead of running the step again.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from proposal_builder.config.business import BusinessConfig
from proposal_builder.config.settings import Settings
from proposal_builder.llm.client import StructuredLLM
from proposal_builder.models.library import Library, WorkTypes


@dataclass
class PipelineContext:
    run_id: str
    input_dir: Path
    settings: Settings
    config: BusinessConfig
    llm_client: Any | None = None  # injectable for tests; real client created on first use
    outputs: dict[str, Any] = field(default_factory=dict)
    # Past proposals whose sections must not be shown to the writer (e.g. a test RFP's own
    # submitted proposal, which sits in the library).
    held_out: set[str] = field(default_factory=set)
    # Changes a person made at an approval (approvals.yaml), e.g. plan picks and hours.
    overrides: dict[str, Any] = field(default_factory=dict)
    _llm: StructuredLLM | None = None
    _library: Library | None = None
    _work_types: WorkTypes | None = None
    _search: Any = None

    @property
    def llm(self) -> StructuredLLM:
        if self._llm is None:
            self._llm = build_llm(self.settings, self.config, self.llm_client)
        return self._llm

    @property
    def library(self) -> Library:
        if self._library is None:
            from proposal_builder.library import allow_unapproved, load_library

            lib = load_library(self.settings.library_dir)
            self._library = allow_unapproved(lib) if self.settings.allow_unapproved_library else lib
        return self._library

    @property
    def work_types(self) -> WorkTypes:
        if self._work_types is None:
            from proposal_builder.library import load_work_types

            self._work_types = load_work_types(self.settings.config_dir)
        return self._work_types

    def library_search(self) -> Any:
        """Keyword + type-of-work + (if enabled and available) meaning search over the library."""
        if self._search is None:
            from proposal_builder.library.embeddings import build_embedder, load_search_config
            from proposal_builder.library.search import LibrarySearch

            cfg = load_search_config(self.settings.config_dir)
            embedder = build_embedder(self.settings.config_dir, self.settings.data_dir) if self.settings.meaning_search else None
            self._search = LibrarySearch(
                self.library,
                self.work_types,
                held_out=self.held_out,
                embedder=embedder,
                weights=cfg.weights,
                min_similarity=cfg.meaning_search.min_similarity,
            )
        return self._search

    @property
    def output_dir(self) -> Path:
        """Where the finished proposal and the team's to-do list are written."""
        return self.settings.data_dir / "output" / self.run_id


def build_llm(settings: Settings, config: BusinessConfig, client: Any | None = None) -> StructuredLLM:
    """The Claude wrapper, using the API key from settings (.env) when one is set."""
    if client is None and settings.anthropic_api_key is not None:
        import anthropic

        # Retries are the wrapper's (recorded and shown), not the SDK's.
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value(), max_retries=0)
    return StructuredLLM(config.pipeline, client=client)


def parallel_map[T, R](fn: Callable[[T], R], items: Iterable[T], *, workers: int = 4) -> list[R]:
    """Runs `fn` over items in a few threads, keeping order. Each thread gets a copy of the
    current context, so calls made inside are still recorded in this run's trace."""
    items = list(items)
    if len(items) <= 1 or workers <= 1:
        return [fn(i) for i in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(contextvars.copy_context().run, fn, i) for i in items]
        return [f.result() for f in futures]


def working_days_before(iso_day: str | None, days: int = 5) -> str:
    """The date `days` working days before `iso_day` (Mon–Fri), or "" if unknown."""
    if not iso_day:
        return ""
    try:
        d = date.fromisoformat(iso_day)
    except ValueError:
        return ""
    left = days
    while left:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d.isoformat()


class Stage(Protocol):
    name: str
    title: str

    @property
    def output_model(self) -> type[BaseModel]: ...

    def run(self, ctx: PipelineContext) -> Any: ...
