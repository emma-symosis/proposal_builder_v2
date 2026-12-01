"""Technical settings: secrets, paths and switches, read from environment variables or a
`.env` file (see `.env.example`). Business rules (models per step, budgets, company facts)
live in the YAML files under `config/` instead — see `business.py`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PB_",
        env_file=BACKEND_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Claude API key. Read from ANTHROPIC_API_KEY (the standard name) or PB_ANTHROPIC_API_KEY,
    # in the environment or backend/.env. If neither is set, the SDK falls back to its own
    # lookup (environment, or an `ant auth login` profile).
    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("PB_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")
    )

    config_dir: Path = BACKEND_ROOT / "config"
    prompts_dir: Path = BACKEND_ROOT / "prompts"
    # The company library (people, projects, methods…). Defaults to the real library
    # (gitignored; cards approved 2026-11-25). Tests always use library/test — see conftest.py.
    library_dir: Path = BACKEND_ROOT / "library" / "real"
    # TEST ONLY: use real library cards the team hasn't approved yet. Approval is assumed in
    # memory for the run (library.yaml is untouched) and every output is marked TEST OUTPUT.
    # Sample-report release approval is never assumed.
    allow_unapproved_library: bool = False
    # Search by meaning with a local embedding model (config/search.yaml). Off in tests so
    # they never download a model.
    meaning_search: bool = True
    # Everything the app writes (traces, uploads, library store). Never committed.
    data_dir: Path = BACKEND_ROOT.parent / "data"

    # Pipeline traces: on by default locally. They contain client RFP text and full prompts,
    # so on Azure set PB_TRACE_ENABLED explicitly.
    trace_enabled: bool = True
    # Free-text label stamped on every run so traces from different pipeline versions can be
    # told apart when compared, e.g. "v2-baseline", "v2-new-budgets".
    pipeline_label: str = "v2"

    @property
    def traces_dir(self) -> Path:
        return self.data_dir / "traces"

    log_level: str = Field(default="INFO")

    # The web app. The frontend's server sends this key with every request (PB_API_KEY in
    # both apps' settings). Unset = local development: the API accepts any caller.
    api_key: SecretStr | None = None
    max_upload_mb: int = 50


@lru_cache
def get_settings() -> Settings:
    return Settings()
