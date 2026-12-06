from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "agent-harness"
    host: str = "0.0.0.0"
    port: int = 8000

    database_url: str = "sqlite+aiosqlite:///./swarm.db"
    checkpointer: str = "memory"  # memory | sqlite | postgres
    checkpointer_url: str = "checkpoints.db"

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
    red_team_slots: int = 3
    strategist_slots: int = 2
    rsi_base_ref: str = "HEAD"
    rsi_interval_s: int = 30
    red_team_policy: str = "majority"  # any | majority

    # ── model routing ────────────────────────────────────────────────
    strategist_backend: str = "codex"  # codex | deepseek
    strategist_model: str = "gpt-6.2-sol"
    strategist_effort: str = "high"
    builder_backends: str = "codex,opencode"  # comma separated, round-robin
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

    @property
    def cors_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
