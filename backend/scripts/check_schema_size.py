"""Checks that every AI answer form still fits the API's size limit for structured outputs.

Why: the API compiles each answer form (Pydantic model → JSON schema) into a grammar and
rejects forms that are too complex ("The compiled grammar is too large"). That happened
twice in November 2026, both times only after a full RFP had been prepared for sending.
Lists of sub-items fill the limit fastest; plain text fields barely count.

Run after changing any model in models/ that is sent to Claude:

    uv run python scripts/check_schema_size.py

Each form is sent with a one-line prompt and a tiny answer length. A rejected form costs
nothing; an accepted one is cut off after a few words (a fraction of a cent).
"""

from __future__ import annotations

import sys

import anthropic

from proposal_builder.config import get_settings, load_business_config
from proposal_builder.library.build import MethodExtract, PersonExtract, ProjectExtract
from proposal_builder.models.proposal import OutlineDesign, ProposalBrief, QualifyAnswer, SectionDraft
from proposal_builder.models.solicitation import MapCore, RfpProfile
from proposal_builder.scorecard.models import ReviewBatch

FORMS = {
    "solicitation_map": [MapCore, RfpProfile],
    "qualify": [QualifyAnswer],
    "outline": [OutlineDesign],
    "proposal_brief": [ProposalBrief],
    "draft_section": [SectionDraft],
    "review": [ReviewBatch],
    "library_build": [ProjectExtract, PersonExtract, MethodExtract],
}


def main() -> int:
    settings = get_settings()
    cfg = load_business_config(settings.config_dir)
    key = settings.anthropic_api_key
    client = anthropic.Anthropic(api_key=key.get_secret_value() if key else None)
    failed = 0
    for step, models in FORMS.items():
        model_name = cfg.pipeline.for_step(step).model
        for form in models:
            try:
                with client.beta.messages.stream(
                    model=model_name,
                    max_tokens=64,
                    messages=[{"role": "user", "content": "Reply with an empty form."}],
                    output_config={"effort": "low"},
                    output_format=form,
                ) as stream:
                    stream.get_final_message()
                verdict = "fits"
            except anthropic.BadRequestError as exc:
                if "grammar" in str(exc):
                    verdict, failed = "TOO LARGE — simplify this form", failed + 1
                else:
                    verdict, failed = f"rejected: {exc}", failed + 1
            except Exception:  # noqa: BLE001 — the answer was cut off on purpose: the form was accepted
                verdict = "fits"
            print(f"{step:18} {form.__name__:16} {model_name:20} {verdict}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
