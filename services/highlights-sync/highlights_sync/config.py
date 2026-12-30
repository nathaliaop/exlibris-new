from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    highlights_source_dir: Path = Path("/data/koreader/highlights")
    obsidian_vault_dir: Path = Path("/vault")
    highlights_subdir: str = "Exlibris"

    # shelf: where books, places and quotes also go. Off while either one is empty.
    shelf_api_url: str = ""
    shelf_api_token: str = ""

    poll_interval_seconds: int = 30
    log_level: str = "INFO"
