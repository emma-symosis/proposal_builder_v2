"""Search by meaning, with an open-source embedding model that runs on our own machine.

An embedding model turns a piece of text into a list of numbers (a vector) so that texts
with similar meaning get similar numbers — "gain entry to our facilities" lands close to
"physical penetration testing" even with no words in common. Nothing is sent to any
service: models run locally through `fastembed` (ONNX runtime, no PyTorch) and are
downloaded once into data/models/.

Card vectors are cached in data/library-index/<model>.json, keyed by a hash of the card
text, so only new or changed cards are re-embedded.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Protocol

import yaml
from pydantic import BaseModel, ConfigDict


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query_prefix: str = ""
    document_prefix: str = ""
    size_mb: int = 0


class MeaningSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    model: str
    min_similarity: float = 0.0


class Weights(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keywords: float = 1.0
    work_type: float = 0.5
    meaning: float = 1.0


class SearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    meaning_search: MeaningSearch
    weights: Weights
    models: dict[str, ModelSpec]


def load_search_config(config_dir: Path) -> SearchConfig:
    return SearchConfig.model_validate(yaml.safe_load((config_dir / "search.yaml").read_text(encoding="utf-8")))


class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def cosine(a: list[float], b: list[float]) -> float:
    """Similarity of two unit-length vectors: 1 = same meaning, 0 = unrelated."""
    return sum(x * y for x, y in zip(a, b, strict=True))


class FastEmbedder:
    """A local embedding model with a vector cache on disk."""

    def __init__(self, name: str, spec: ModelSpec, *, models_dir: Path, cache_dir: Path) -> None:
        from fastembed import TextEmbedding  # imported here: loading the runtime takes a moment

        self.name, self.spec = name, spec
        models_dir.mkdir(parents=True, exist_ok=True)
        self._model = TextEmbedding(model_name=name, cache_dir=str(models_dir))
        self._cache_path = cache_dir / f"{name.replace('/', '__')}.json"
        self._cache: dict[str, list[float]] = {}
        if self._cache_path.exists():
            self._cache = json.loads(self._cache_path.read_text(encoding="utf-8"))

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        missing = [t for t in dict.fromkeys(texts) if self._key(t) not in self._cache]
        if missing:
            vectors = self._model.embed([self.spec.document_prefix + t for t in missing])
            for t, v in zip(missing, vectors, strict=True):
                self._cache[self._key(t)] = _unit([float(x) for x in v])
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(json.dumps(self._cache), encoding="utf-8")
        return [self._cache[self._key(t)] for t in texts]

    def embed_query(self, text: str) -> list[float]:
        v = next(iter(self._model.embed([self.spec.query_prefix + text])))
        return _unit([float(x) for x in v])


def build_embedder(config_dir: Path, data_dir: Path, model: str | None = None) -> Embedder | None:
    """The configured embedder, or None when meaning search is switched off. A model that
    can't be loaded (e.g. no network for the first download) is reported, and search falls
    back to keywords + type of work rather than failing."""
    cfg = load_search_config(config_dir)
    name = model or cfg.meaning_search.model
    if model is None and not cfg.meaning_search.enabled:
        return None
    spec = cfg.models.get(name, ModelSpec())
    try:
        return FastEmbedder(name, spec, models_dir=data_dir / "models", cache_dir=data_dir / "library-index")
    except Exception as exc:  # noqa: BLE001
        from proposal_builder.observability.trace import trace_event

        trace_event("library", "meaning-search-unavailable", level="warn", model=name, error=f"{type(exc).__name__}: {exc}")
        return None
