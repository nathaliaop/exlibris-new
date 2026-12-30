from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    vocab_db_path: Path = Path("/data/koreader/vocabulary_builder.sqlite3")
    highlights_dir: Path = Path("/data/koreader/highlights")
    sync_nook_highlights: bool = True
    nook_highlight_drawer: str = "underscore"
    state_db_path: Path = Path("/state/state.sqlite3")

    app_api_url: str = "http://localhost:8000/api"
    app_api_token: str = ""
    app_auth_header: str = "Authorization"

    poll_interval_seconds: int = 60
    retry_interval_seconds: int = 300
    outbox_tick_seconds: int = 5
    request_timeout_seconds: float = 15.0

    grimmory_opds_url: str = ""
    grimmory_opds_username: str = ""
    grimmory_opds_password: str = ""
    grimmory_miss_ttl_days: int = 1

    log_level: str = "INFO"
