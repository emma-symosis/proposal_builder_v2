"""The one place the backend talks to Claude.

Every pipeline step calls `StructuredLLM.call(step, OutputModel, system=..., user=...)` and
gets back a validated Pydantic object — or a clear exception. Nothing else imports the
Anthropic SDK. This wrapper:

- looks the step up in config/pipeline.yaml (model, effort, max_tokens, fallback) — no
  model names in code;
- asks for structured output with the Pydantic model as the schema (`output_format`), so
  the answer is validated by the SDK instead of parsed by hand;
- always streams (the SDK refuses non-streaming requests with large max_tokens) and takes
  the final message;
- turns the quiet failure modes into exceptions: cut off at max_tokens, refused, or an
  answer that didn't match the schema;
- records every call (request, response, stop reason, tokens, time, fallback) in the trace.

- retries what is worth retrying, and records every retry as a visible warning:
  busy servers, rate limits and network drops up to 5 times with growing waits (about
  2.5 minutes in all); an answer in the wrong shape or cut off, once (a cut-off one with
  more room). A bad key, an invalid request, a spending limit or a refusal is not retried.
  `describe_failure()` turns any of these into a plain sentence for people.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel

from proposal_builder.config.business import PipelineConfig, ResolvedStepConfig
from proposal_builder.observability.trace import record_llm_call, trace_event

T = TypeVar("T", bound=BaseModel)

# Server-side refusal fallback: if the model declines (e.g. a security classifier misreads
# penetration-testing language), the API re-runs the request on a fallback model in the
# same call and reports it in usage.iterations. "default" lets the API choose the model.
REFUSAL_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Waits before each retry of a temporary failure (busy servers, rate limit, network): 5 retries,
# about 2.5 minutes in all. A server's own "retry after" is used when it asks for longer.
TEMPORARY_WAITS = (5.0, 15.0, 30.0, 45.0, 60.0)
MAX_WAIT = 90.0
# An answer in the wrong shape, or cut off, is asked for once more; a cut-off one with more room.
BAD_ANSWER_RETRIES = 1
TRUNCATION_GROWTH = 1.5
MAX_TOKENS_CEILING = 64000
TEMPORARY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


class LLMError(Exception):
    """Base class for a Claude call that did not produce a usable answer."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(f"[{step}] {message}")
        self.step = step


class TruncatedOutputError(LLMError):
    """The answer hit max_tokens and was cut off. Raise the step's max_tokens in
    config/pipeline.yaml or make the step ask for less."""


class RefusalError(LLMError):
    """The model (and any fallback) declined the request."""


class SchemaMismatchError(LLMError):
    """The answer did not validate against the expected Pydantic model."""


class StructuredLLM:
    def __init__(
        self, pipeline: PipelineConfig, client: Any | None = None, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._pipeline = pipeline
        # `client` is injectable for tests. The real client finds credentials itself
        # (ANTHROPIC_API_KEY, or an `ant auth login` profile). Its own retries are off: this
        # wrapper retries, so that every retry is recorded and shown.
        self._client = client if client is not None else anthropic.Anthropic(max_retries=0)
        self._sleep = sleep

    def step_config(self, step: str) -> ResolvedStepConfig:
        return self._pipeline.for_step(step)

    def call(
        self,
        step: str,
        output_model: type[T],
        *,
        system: str,
        user: str | list[dict[str, Any]],
        meta: dict[str, Any] | None = None,
    ) -> T:
        """Asks once, retrying what is worth retrying (see the module notes); raises the last
        failure when retries run out. Every retry is a warning in the trace."""
        cfg = self.step_config(step)
        max_tokens = cfg.max_tokens
        temporary = bad = 0
        while True:
            try:
                return self._once(step, output_model, system=system, user=user, meta=meta, max_tokens=max_tokens)
            except Exception as exc:
                kind = failure_kind(exc)
                if kind == "temporary" and temporary < len(TEMPORARY_WAITS):
                    wait = max(TEMPORARY_WAITS[temporary], min(_retry_after(exc), MAX_WAIT))
                    temporary += 1
                    self._retrying(step, meta, exc, temporary, len(TEMPORARY_WAITS), wait)
                    self._sleep(wait)
                elif kind == "bad_answer" and bad < BAD_ANSWER_RETRIES:
                    bad += 1
                    if isinstance(exc, TruncatedOutputError):
                        max_tokens = min(int(max_tokens * TRUNCATION_GROWTH), max(MAX_TOKENS_CEILING, max_tokens))
                    self._retrying(step, meta, exc, bad, BAD_ANSWER_RETRIES, 0.0)
                else:
                    if temporary or bad:
                        trace_event(
                            step,
                            "ai-gave-up",
                            level="error",
                            item=(meta or {}).get("item", ""),
                            tries=1 + temporary + bad,
                            reason=describe_failure(exc),
                        )
                    raise

    @staticmethod
    def _retrying(step: str, meta: dict[str, Any] | None, exc: Exception, n: int, of: int, wait: float) -> None:
        trace_event(
            step,
            "ai-retry",
            level="warn",
            item=(meta or {}).get("item", ""),
            section=(meta or {}).get("section", ""),
            retry=n,
            of=of,
            wait_s=round(wait, 1),
            reason=describe_failure(exc),
        )

    def _once(
        self,
        step: str,
        output_model: type[T],
        *,
        system: str,
        user: str | list[dict[str, Any]],
        meta: dict[str, Any] | None,
        max_tokens: int,
    ) -> T:
        cfg = self.step_config(step)
        request: dict[str, Any] = {
            "model": cfg.model,
            "max_tokens": max_tokens,
            # The system prompt is the stable prefix across calls of the same step — cache it.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": cfg.effort},
        }
        if cfg.refusal_fallback:
            request["betas"] = [REFUSAL_FALLBACK_BETA]
            request["fallbacks"] = "default"

        # What gets written to the trace: the request plus the schema's name and shape.
        recorded = {**request, "output_format": {"model": output_model.__name__, "schema": output_model.model_json_schema()}}

        started = time.monotonic()
        response = None
        try:
            with self._client.beta.messages.stream(**request, output_format=output_model) as stream:
                response = stream.get_final_message()
        except anthropic.APIError as exc:
            record_llm_call(step=step, request=recorded, response=None, error=exc, ms=_ms(started), meta=meta)
            raise
        except Exception as exc:  # validation errors from parsing land here
            record_llm_call(step=step, request=recorded, response=response, error=exc, ms=_ms(started), meta=meta)
            raise SchemaMismatchError(step, f"answer did not match {output_model.__name__}: {exc}") from exc

        usage = _usage_dict(response)
        cost = self._pipeline.estimate_cost(cfg.model, usage)
        record_llm_call(
            step=step,
            request=recorded,
            response=response,
            error=None,
            ms=_ms(started),
            meta={**(meta or {}), "estimated_cost_usd": cost},
        )

        stop = getattr(response, "stop_reason", None)
        if stop == "max_tokens":
            thinking = ((usage or {}).get("output_tokens_details") or {}).get("thinking_tokens") if usage else None
            hint = ""
            if isinstance(thinking, int) and thinking >= max_tokens * 0.9:
                hint = (
                    f" — {thinking} of them were spent thinking, so no answer was written. Lower `effort` or raise"
                    f" `max_tokens` for '{step}' in config/pipeline.yaml."
                )
            raise TruncatedOutputError(step, f"answer cut off at max_tokens={max_tokens}{hint}")
        if stop == "refusal":
            details = getattr(response, "stop_details", None)
            raise RefusalError(step, f"request declined ({getattr(details, 'category', None) or 'no category'})")

        parsed = getattr(response, "parsed_output", None)
        if parsed is None:
            raise SchemaMismatchError(step, f"no structured answer returned (stop_reason={stop})")
        return parsed


def failure_kind(exc: BaseException) -> str:
    """'temporary' (worth waiting and retrying), 'bad_answer' (worth asking once more) or 'final'."""
    if isinstance(exc, (TruncatedOutputError, SchemaMismatchError)):
        return "bad_answer"
    if isinstance(exc, anthropic.APIConnectionError):  # includes timeouts
        return "temporary"
    if isinstance(exc, anthropic.APIStatusError):
        return "temporary" if exc.status_code in TEMPORARY_STATUS else "final"
    return "final"


def describe_failure(exc: BaseException) -> str:
    """One plain sentence for people: what went wrong with the AI call, and what to do."""
    if getattr(exc, "plain_message", False):  # our own errors that are already written for people
        return str(exc)
    if isinstance(exc, TruncatedOutputError):
        return "Claude's answer was cut off before it finished (it ran out of room)."
    if isinstance(exc, RefusalError):
        return "Claude declined to answer this request."
    if isinstance(exc, SchemaMismatchError):
        return "Claude's answer came back in the wrong format."
    if isinstance(exc, anthropic.APITimeoutError):
        return "Claude took too long to answer (timed out)."
    if isinstance(exc, anthropic.APIConnectionError):
        return "Couldn't reach Anthropic — a network problem."
    if isinstance(exc, anthropic.APIStatusError):
        code = exc.status_code
        if code == 529:
            return "Anthropic's servers were busy (overloaded)."
        if code == 429:
            return "Too many requests to Claude at once (rate limit)."
        if code >= 500:
            return "Anthropic's service had a temporary error."
        if code == 401:
            return "The Anthropic API key was refused — check ANTHROPIC_API_KEY in the backend's .env."
        if code == 402 or "spend" in type(exc).__name__.lower() or "billing" in str(exc).lower():
            return "The Anthropic account's spending limit or billing stopped the request."
        if code == 403:
            return "The Anthropic API key isn't allowed to make this request."
        if code == 413:
            return "The request to Claude was too large."
        return f"Claude rejected the request as invalid ({code}): {_short(str(exc))}"
    if isinstance(exc, LLMError):
        return _short(str(exc))
    return f"{type(exc).__name__}: {_short(str(exc))}"


def _short(text: str, n: int = 200) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _retry_after(exc: BaseException) -> float:
    response = getattr(exc, "response", None)
    try:
        return float(response.headers.get("retry-after", 0)) if response is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _usage_dict(response: Any) -> dict[str, Any] | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    if hasattr(usage, "model_dump"):
        return usage.model_dump()
    return {k: v for k, v in vars(usage).items() if not k.startswith("_")}


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
