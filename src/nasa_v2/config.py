"""Runtime configuration for the isolated ``nasa_v2`` pipeline.

No secrets or database credentials are hardcoded here. Values load in ascending
priority (later sources override earlier ones):

1. Project ``.env`` file (gitignored, located next to ``pyproject.toml``)
2. User-level external secrets file (``~/.nasa_disruptions/.env``)
3. Custom file path pointed to by the ``NASA_ENV_FILE`` environment variable
4. Process / OS environment variables (highest priority)
"""

import os
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_STRUCTURED_METHODS = frozenset({"json_schema", "function_calling", "json_mode"})
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_USER_ENV_FILE = Path.home() / ".nasa_disruptions" / ".env"


def resolve_env_files() -> tuple[Path, ...]:
    """Return candidate ``.env`` files in ascending override order."""
    files: list[Path] = [_PROJECT_ROOT / ".env", _USER_ENV_FILE]
    override = os.environ.get("NASA_ENV_FILE", "").strip()
    if override:
        files.append(Path(override).expanduser())
    return tuple(files)


class V2Settings(BaseSettings):
    """Settings for ``nasa_v2``, kept isolated from the v1 pipeline."""

    model_config = SettingsConfigDict(
        env_file=resolve_env_files(),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database (uses its own Postgres schema "v2" inside the existing DB)
    database_url: str = ""
    v2_db_schema: str = "v2"

    # Isolated v2 disk paths (gitignored; override via env to store outside workspace)
    v2_input_msg_dir: str = "Störmeldungen"
    v2_blob_storage_dir: str = "data/v2/blobs"
    v2_runs_dir: str = "data/v2/runs"

    # Academic Cloud SAIA / OpenAI-compatible LLM endpoint
    saia_base_url: str = ""
    saia_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_structured_method: str = "json_schema"
    llm_timeout_seconds: int = 60
    llm_max_retries: int = 2

    # Attachment & prompt limits
    max_attachment_chars: int = 8000
    max_tabular_file_mb: int = 20

    # Experiment versioning
    schema_version: str = "3.0-de"
    prompt_version: str = "v3.1-de-v2"

    @field_validator("llm_structured_method")
    @classmethod
    def _validate_structured_method(cls, value: str) -> str:
        if value not in _STRUCTURED_METHODS:
            allowed = ", ".join(sorted(_STRUCTURED_METHODS))
            raise ValueError(f"llm_structured_method must be one of: {allowed}")
        return value

    @field_validator("v2_db_schema")
    @classmethod
    def _validate_db_schema(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.isidentifier():
            raise ValueError("v2_db_schema must be a valid SQL identifier (e.g. 'v2')")
        return cleaned

    def resolved_input_dir(self) -> Path:
        """Resolve ``v2_input_msg_dir`` (defaults to ``Störmeldungen``, overridable via env)."""
        raw = self.v2_input_msg_dir.strip() or "Störmeldungen"
        path = Path(raw).expanduser()
        return path if path.is_absolute() else _PROJECT_ROOT / path

    def resolved_blob_dir(self) -> Path:
        """Resolve ``v2_blob_storage_dir`` (supports external paths outside workspace)."""
        raw = self.v2_blob_storage_dir.strip() or "data/v2/blobs"
        path = Path(raw).expanduser()
        return path if path.is_absolute() else _PROJECT_ROOT / path

    def resolved_runs_dir(self) -> Path:
        """Resolve ``v2_runs_dir`` (supports external paths outside workspace)."""
        raw = self.v2_runs_dir.strip() or "data/v2/runs"
        path = Path(raw).expanduser()
        return path if path.is_absolute() else _PROJECT_ROOT / path

    def has_llm_credentials(self) -> bool:
        """Return True when both an API key and a model name are configured."""
        return bool(self.saia_api_key.get_secret_value().strip() and self.llm_model.strip())


def get_v2_settings() -> V2Settings:
    """Build fresh ``V2Settings`` from current OS env vars and ``.env`` files."""
    return V2Settings(_env_file=resolve_env_files())
