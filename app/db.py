from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY,
    telegram_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    username TEXT,
    is_source INTEGER NOT NULL DEFAULT 0,
    is_destination INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY,
    source_channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    destination_channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'copy' CHECK (mode IN ('copy', 'forward')),
    include_keywords TEXT NOT NULL DEFAULT '',
    exclude_keywords TEXT NOT NULL DEFAULT '',
    media_types TEXT NOT NULL DEFAULT 'all',
    caption_prefix TEXT NOT NULL DEFAULT '',
    caption_suffix TEXT NOT NULL DEFAULT '',
    quiet_start TEXT,
    quiet_end TEXT,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    rule_id INTEGER NOT NULL REFERENCES rules(id) ON DELETE CASCADE,
    source_message_id INTEGER NOT NULL,
    destination_message_id INTEGER,
    source_telegram_id TEXT,
    destination_telegram_id TEXT,
    mode TEXT,
    caption_prefix TEXT,
    caption_suffix TEXT,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (rule_id, source_message_id)
);
CREATE TABLE IF NOT EXISTS invite_links (
    id INTEGER PRIMARY KEY,
    destination_channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    invite_url TEXT NOT NULL UNIQUE,
    expires_at TEXT,
    usage_limit INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    revoked_at TEXT
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(deliveries)")
            }
            additions = {
                "source_telegram_id": "TEXT",
                "destination_telegram_id": "TEXT",
                "mode": "TEXT",
                "caption_prefix": "TEXT",
                "caption_suffix": "TEXT",
            }
            for name, column_type in additions.items():
                if name not in columns:
                    connection.execute(f"ALTER TABLE deliveries ADD COLUMN {name} {column_type}")
            connection.execute(
                """
                UPDATE deliveries SET
                    source_telegram_id = COALESCE(source_telegram_id, (
                        SELECT s.telegram_id FROM rules r
                        JOIN channels s ON s.id = r.source_channel_id
                        WHERE r.id = deliveries.rule_id
                    )),
                    destination_telegram_id = COALESCE(destination_telegram_id, (
                        SELECT d.telegram_id FROM rules r
                        JOIN channels d ON d.id = r.destination_channel_id
                        WHERE r.id = deliveries.rule_id
                    )),
                    mode = COALESCE(mode, (SELECT mode FROM rules r WHERE r.id = deliveries.rule_id)),
                    caption_prefix = COALESCE(caption_prefix, (
                        SELECT caption_prefix FROM rules r WHERE r.id = deliveries.rule_id
                    )),
                    caption_suffix = COALESCE(caption_suffix, (
                        SELECT caption_suffix FROM rules r WHERE r.id = deliveries.rule_id
                    ))
                WHERE source_telegram_id IS NULL OR destination_telegram_id IS NULL
                   OR mode IS NULL OR caption_prefix IS NULL OR caption_suffix IS NULL
                """
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
