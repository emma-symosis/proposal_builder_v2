"""Business rules loaded from `config/*.yaml` and validated with Pydantic.

These files are meant to be edited by the team without touching code. Loading fails with a
clear error if a value is malformed (e.g. a budget range whose min is above its max), so a
typo can never silently change how proposals are built.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ── pipeline.yaml ───────────────────────────────────────────────────────────────────────


class StepModelConfig(_Strict):
    model: str | None = None
    effort: Effort | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    refusal_fallback: bool | None = None


class ResolvedStepConfig(_Strict):
    """A step's settings after filling gaps from `defaults` — what the LLM client uses."""

    step: str
    model: str
    effort: Effort
    max_tokens: int
    refusal_fallback: bool


class ModelPrice(_Strict):
    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write: float = Field(ge=0)


class PipelineConfig(_Strict):
    defaults: StepModelConfig
    steps: dict[str, StepModelConfig] = {}
    prices_per_million: dict[str, ModelPrice] = {}

    def estimate_cost(self, model: str | None, usage: dict[str, object] | None) -> float | None:
        """Estimated USD for one call from its usage numbers; None if the model has no price."""
        price = self.prices_per_million.get(model or "")
        if price is None or not usage:
            return None

        def n(key: str) -> float:
            v = usage.get(key)
            return float(v) if isinstance(v, (int, float)) else 0.0

        return round(
            (
                n("input_tokens") * price.input
                + n("output_tokens") * price.output
                + n("cache_read_input_tokens") * price.cache_read
                + n("cache_creation_input_tokens") * price.cache_write
            )
            / 1_000_000,
            4,
        )

    @model_validator(mode="after")
    def _defaults_complete(self) -> PipelineConfig:
        d = self.defaults
        missing = [k for k in ("model", "effort", "max_tokens", "refusal_fallback") if getattr(d, k) is None]
        if missing:
            raise ValueError(f"pipeline.yaml `defaults` must set: {', '.join(missing)}")
        return self

    def for_step(self, step: str) -> ResolvedStepConfig:
        override = self.steps.get(step, StepModelConfig())
        d = self.defaults
        return ResolvedStepConfig(
            step=step,
            model=override.model or d.model,  # type: ignore[arg-type]
            effort=override.effort or d.effort,  # type: ignore[arg-type]
            max_tokens=override.max_tokens or d.max_tokens,  # type: ignore[arg-type]
            refusal_fallback=d.refusal_fallback if override.refusal_fallback is None else override.refusal_fallback,  # type: ignore[arg-type]
        )


# ── budgets.yaml ────────────────────────────────────────────────────────────────────────


class WordRange(_Strict):
    min: int = Field(ge=0)
    max: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> WordRange:
        if self.min > self.max:
            raise ValueError(f"word range min ({self.min}) is above max ({self.max})")
        return self


class ProposalTypeBudget(_Strict):
    label: str
    default_total_words: int | None = Field(default=None, gt=0)
    words_per_item: WordRange | None = None

    @model_validator(mode="after")
    def _has_a_budget(self) -> ProposalTypeBudget:
        if self.default_total_words is None and self.words_per_item is None:
            raise ValueError(f"proposal type '{self.label}' needs default_total_words or words_per_item")
        return self


class Budgets(_Strict):
    words_per_page: int = Field(gt=0)
    proposal_types: dict[str, ProposalTypeBudget]
    section_kinds: dict[str, WordRange]
    overrun_tolerance: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _has_other(self) -> Budgets:
        if "other" not in self.section_kinds:
            raise ValueError("budgets.yaml section_kinds must include an 'other' fallback")
        return self

    def words_for_pages(self, pages: int) -> int:
        return pages * self.words_per_page

    def pages_for_words(self, words: int) -> float:
        return round(words / self.words_per_page, 1)


# ── facts.yaml ──────────────────────────────────────────────────────────────────────────


class Fact(_Strict):
    value: Any = None
    source: str
    verified: bool = False
    notes: str | None = None


class Certification(_Strict):
    name: str
    source: str
    expires: date | None = None
    verified: bool = False


class InsurancePolicy(_Strict):
    type: str
    carrier: str
    policy_number: str | None = None
    limit: str
    expires: date | None = None
    source: str
    verified: bool = False


class Insurance(_Strict):
    notes: str = ""
    policies: list[InsurancePolicy] = []


class FactSheet(_Strict):
    company: dict[str, Fact]
    certifications: list[Certification] = []
    insurance: Insurance = Insurance()

    def placeholder_values(self) -> dict[str, Any]:
        """Values that `{{company.<key>}}` placeholders resolve to. Missing (null) facts are
        left out on purpose, so an unfilled placeholder is reported instead of printing 'None'."""
        return {f"company.{k}": f.value for k, f in self.company.items() if f.value is not None}

    def problems(self, today: date | None = None) -> list[str]:
        """Everything a person should look at before facts are trusted in a proposal."""
        today = today or date.today()
        out: list[str] = []
        for key, f in self.company.items():
            if f.value is None:
                out.append(f"company.{key}: no value")
            elif not f.verified:
                out.append(f"company.{key}: not verified")
            if f.notes and "CONFLICT" in f.notes.upper():
                out.append(f"company.{key}: {f.notes}")
        for p in self.insurance.policies:
            if p.expires and p.expires < today:
                out.append(f"insurance '{p.type}': EXPIRED on {p.expires.isoformat()}")
        for c in self.certifications:
            if c.expires and c.expires < today:
                out.append(f"certification '{c.name}': EXPIRED on {c.expires.isoformat()}")
        return out


# ── proposal_template.yaml ──────────────────────────────────────────────────────────────

TemplateInclude = Literal["always", "when_clarifications", "when_pricing", "when_samples", "when_forms", "if_room"]


class TemplateSection(_Strict):
    id: str
    heading: str
    kind: str
    include: TemplateInclude = "always"
    parent: str = ""
    purpose: str = ""


class ProposalTemplate(_Strict):
    """The house proposal structure (config/proposal_template.yaml)."""

    sections: list[TemplateSection]

    @model_validator(mode="after")
    def _consistent(self) -> ProposalTemplate:
        from typing import get_args

        from proposal_builder.models.solicitation import SectionKind

        kinds = set(get_args(SectionKind))
        ids = [s.id for s in self.sections]
        if len(ids) != len(set(ids)):
            raise ValueError("proposal_template.yaml: section ids must be unique")
        for s in self.sections:
            if s.kind not in kinds:
                raise ValueError(f"proposal_template.yaml: section '{s.id}' has unknown kind '{s.kind}'")
            if s.parent and s.parent not in ids[: ids.index(s.id)]:
                raise ValueError(f"proposal_template.yaml: section '{s.id}' must come after its parent '{s.parent}'")
        return self

    def get(self, sid: str) -> TemplateSection | None:
        return next((s for s in self.sections if s.id == sid), None)


# ── loading ─────────────────────────────────────────────────────────────────────────────


class BusinessConfig(_Strict):
    pipeline: PipelineConfig
    budgets: Budgets
    facts: FactSheet
    template: ProposalTemplate


def _read_yaml(path: Path) -> Any:
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_business_config(config_dir: Path) -> BusinessConfig:
    return BusinessConfig(
        pipeline=PipelineConfig.model_validate(_read_yaml(config_dir / "pipeline.yaml")),
        budgets=Budgets.model_validate(_read_yaml(config_dir / "budgets.yaml")),
        facts=FactSheet.model_validate(_read_yaml(config_dir / "facts.yaml")),
        template=ProposalTemplate.model_validate(_read_yaml(config_dir / "proposal_template.yaml")),
    )
