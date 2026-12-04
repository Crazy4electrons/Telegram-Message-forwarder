from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    dashboard_password: str | None
    telegram_api_id: int | None
    telegram_api_hash: str | None
    host: str
    port: int
    cookie_secure: bool

    @classmethod
    def from_env(cls) -> "Settings":
        api_id = os.getenv("TELEGRAM_API_ID", "").strip()
        return cls(
            data_dir=Path(os.getenv("APP_DATA_DIR", "data")).expanduser(),
            dashboard_password=os.getenv("DASHBOARD_PASSWORD") or None,
            telegram_api_id=int(api_id) if api_id else None,
            telegram_api_hash=os.getenv("TELEGRAM_API_HASH") or None,
            host=os.getenv("APP_HOST", "127.0.0.1"),
            port=int(os.getenv("APP_PORT", "8000")),
            cookie_secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        )
