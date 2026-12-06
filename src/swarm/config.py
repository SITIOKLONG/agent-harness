from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .install import INSTALL_DIR


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "agent-harness"
    instance_id: str = ""
    fleet_read_token: str = ""
    fleet_registry: Path | None = None
    dashboard_audit_file: Path | None = None
    learning_replay_dir: Path | None = None
    external_worker_tokens: dict[str, str] = {}
    host_release_ref: str = ""
    host_deployment_token_sha256: str = ""
    host: str = "0.0.0.0"
    port: int = 8000

    database_url: str = "sqlite+aiosqlite:///./swarm.db"
    checkpointer: str = "memory"  # memory | sqlite | postgres
    checkpointer_url: str = "checkpoints.db"

    delegated_projects: str = ""
    profiles_dir: str = "profiles"
    runs_dir: str = "runs"

    builder_backend: str = "mock"  # mock | codex
    codex_bin: str = "codex"
    codex_home: str | None = None
    codex_extra_args: str = ""
    builder_timeout_s: int = 300

    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-chat"

    worker_url: str = ""
    worker_token: str = ""

    builder_slots: int = 3
    lead_slots: int = 1
    red_team_slots: int = 3
    strategist_slots: int = 2
    rsi_project: str = "agent-harness"
    rsi_base_ref: str = "HEAD"
    work_checks_dir: Path | None = None
    rsi_interval_s: int = 30
    self_review_interval_s: int = Field(default=900, ge=1)
    self_review_timeout_s: int = Field(default=15, ge=1, le=60)
    rsi_auto_evidence: bool = True
    rsi_policy_evolution: bool = True
    rsi_audit_interval_s: int = 120
    rsi_evidence_retries: int = 2
    red_team_policy: str = "majority"  # any | majority

    # ── model routing ────────────────────────────────────────────────
    anthropic_api_key: str = ""
    visual_opus_model: str = ""
    lead_model: str = "deepseek-flash"
    strategist_backend: str = "codex"  # codex | deepseek
    strategist_model: str = "gpt-6.2-sol"
    strategist_effort: str = "high"
    builder_backends: str = ""  # optional explicit round-robin override
    opencode_bin: str = "opencode"
    opencode_model: str = "opencode/deepseek-v4.1-flash-free"
    red_team_backends: str = "deepseek,codex"
    red_team_codex_model: str = "gpt-6.2-sol"
    red_team_effort: str = "high"

    # ── writer / report ──────────────────────────────────────────────
    report_enabled: bool = True
    writer_backend: str = "deepseek"  # deepseek | codex
    writer_model: str = "deepseek-flash"
    writer_codex_model: str = "gpt-6.2-sol"
    writer_effort: str = "high"
    pdf_engine: str = "xelatex"

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    dashboard_user: str = "admin"
    dashboard_password: str = ""
    max_attempts: int = 2
    auto_approve: bool = True
    run_budget_s: int = 3600
    log_level: str = "INFO"

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings,
    ):
        if Path(INSTALL_DIR).is_dir():
            return init_settings, dotenv_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    @property
    def cors_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    result = Settings()
    if Path(INSTALL_DIR).is_dir():
        if not result.instance_id or not result.dashboard_password or not result.fleet_read_token:
            raise ValueError("incomplete installation .env")
        result.profiles_dir = str(Path(INSTALL_DIR, "profiles").resolve())
        if result.codex_home:
            result.codex_home = str(Path(result.codex_home).resolve())
    return result


settings = get_settings()
