import sqlite3

from app.db import Database


def test_database_initializes_and_cascades_rules(tmp_path):
    database = Database(tmp_path / "test.sqlite3")
    database.initialize()
    with database.connect() as connection:
        connection.execute(
            "INSERT INTO channels (telegram_id, title, is_source, is_destination) VALUES ('-1001', 'A', 1, 0)"
        )
        connection.execute(
            "INSERT INTO channels (telegram_id, title, is_source, is_destination) VALUES ('-1002', 'B', 0, 1)"
        )
        connection.execute(
            "INSERT INTO rules (source_channel_id, destination_channel_id) VALUES (1, 2)"
        )
        connection.execute("DELETE FROM channels WHERE id = 1")
        remaining = connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    assert remaining == 0


def test_database_backfills_route_snapshots_for_existing_deliveries(tmp_path):
    path = tmp_path / "existing.sqlite3"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE channels (id INTEGER PRIMARY KEY, telegram_id TEXT, title TEXT);
        CREATE TABLE rules (
            id INTEGER PRIMARY KEY, source_channel_id INTEGER, destination_channel_id INTEGER,
            mode TEXT, caption_prefix TEXT, caption_suffix TEXT
        );
        CREATE TABLE deliveries (
            id INTEGER PRIMARY KEY, rule_id INTEGER, source_message_id INTEGER,
            destination_message_id INTEGER, status TEXT, error TEXT,
            created_at TEXT, updated_at TEXT
        );
        INSERT INTO channels VALUES (1, '-1001', 'Source');
        INSERT INTO channels VALUES (2, '-1002', 'Destination');
        INSERT INTO rules VALUES (1, 1, 2, 'copy', 'Start ', ' End');
        INSERT INTO deliveries VALUES (1, 1, 42, 84, 'sent', NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
        """
    )
    connection.close()

    database = Database(path)
    database.initialize()
    with database.connect() as connection:
        delivery = connection.execute("SELECT * FROM deliveries WHERE id = 1").fetchone()

    assert delivery["source_telegram_id"] == "-1001"
    assert delivery["destination_telegram_id"] == "-1002"
    assert delivery["mode"] == "copy"
    assert delivery["caption_prefix"] == "Start "
