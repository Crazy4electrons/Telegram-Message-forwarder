from __future__ import annotations

import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from telethon import events, types

from app.db import Database
from app.rules import is_quiet_now, matches_filters
from app.telegram import TelegramService

logger = logging.getLogger(__name__)


class ForwardingEngine:
    def __init__(self, database: Database, telegram: TelegramService) -> None:
        self.database = database
        self.telegram = telegram
        self.attached = False

    def attach(self) -> None:
        client = self.telegram.client
        if not client or self.attached:
            return
        client.add_event_handler(self._on_message, events.NewMessage())
        client.add_event_handler(self._on_album, events.Album())
        client.add_event_handler(self._on_edit, events.MessageEdited())
        self.attached = True

    async def _on_message(self, event: events.NewMessage.Event) -> None:
        message = event.message
        if message.out or message.grouped_id:
            return
        await self._process(event.chat_id, [message])

    async def _on_album(self, event: events.Album.Event) -> None:
        messages = [message for message in event.messages if not message.out]
        if messages:
            await self._process(event.chat_id, messages)

    async def _process(self, source_id: int, messages: list[Any]) -> None:
        with self.database.connect() as connection:
            rules = connection.execute(
                """
                SELECT r.*, s.telegram_id AS source_telegram_id,
                       d.telegram_id AS destination_telegram_id
                FROM rules r
                JOIN channels s ON s.id = r.source_channel_id
                JOIN channels d ON d.id = r.destination_channel_id
                WHERE r.enabled = 1 AND s.telegram_id = ?
                """,
                (str(source_id),),
            ).fetchall()

        for rule in rules:
            with self.database.connect() as connection:
                delivered_ids = {
                    row["source_message_id"]
                    for row in connection.execute(
                        """
                        SELECT source_message_id FROM deliveries
                        WHERE rule_id = ? AND status IN ('sent', 'skipped', 'edit_failed')
                        """,
                        (rule["id"],),
                    ).fetchall()
                }
            filtered = [
                message for message in messages
                if message.id not in delivered_ids
                if matches_filters(
                    message.message or "",
                    media_type(message),
                    rule["include_keywords"],
                    rule["exclude_keywords"],
                    rule["media_types"],
                )
            ]
            if not filtered:
                continue
            if is_quiet_now(
                datetime.now(timezone.utc),
                rule["quiet_start"],
                rule["quiet_end"],
                rule["timezone"],
            ):
                for message in filtered:
                    self._record(rule, message.id, None, "skipped", "Quiet hours")
                continue
            try:
                result = await self._deliver(rule, source_id, filtered)
                for index, message in enumerate(filtered):
                    destination_id = result[min(index, len(result) - 1)].id
                    self._record(rule, message.id, destination_id, "sent", None)
            except Exception as error:
                logger.exception("Telegram delivery failed for rule %s", rule["id"])
                for message in filtered:
                    self._record(rule, message.id, None, "failed", safe_error(error))

    async def _deliver(self, rule: Any, source_id: int, messages: list[Any]) -> list[Any]:
        client = self.telegram.require_client()
        destination_id = int(rule["destination_telegram_id"])
        if rule["mode"] == "forward":
            result = await client.forward_messages(
                destination_id,
                [message.id for message in messages],
                from_peer=source_id,
            )
            return result if isinstance(result, list) else [result]

        prefix = rule["caption_prefix"]
        suffix = rule["caption_suffix"]
        if all(not message.media for message in messages):
            output = []
            for message in messages:
                text = f"{prefix}{message.message or ''}{suffix}"
                output.append(
                    await client.send_message(
                        destination_id,
                        text,
                        formatting_entities=message.entities if not prefix and not suffix else None,
                    )
                )
            return output

        with tempfile.TemporaryDirectory(prefix="telegram-forward-") as directory:
            files: list[str] = []
            captions: list[str] = []
            for index, message in enumerate(messages):
                if not message.media:
                    raise ValueError("Telegram albums cannot mix plain text with media.")
                file_info = message.file
                extension = getattr(file_info, "ext", None) or {
                    "photo": ".jpg",
                    "video": ".mp4",
                    "voice": ".ogg",
                    "audio": ".mp3",
                }.get(media_type(message), "")
                extension = extension if extension.startswith(".") else f".{extension}"
                target = str(Path(directory) / f"media-{index}{extension}")
                downloaded = await client.download_media(message, file=target)
                if not downloaded:
                    raise ValueError(f"Could not download source media message {message.id}.")
                files.append(str(downloaded))
                captions.append(f"{prefix}{message.message or ''}{suffix}")
            sent = await client.send_file(
                destination_id,
                files,
                caption=captions,
                force_document=False,
                voice_note=len(messages) == 1 and media_type(messages[0]) == "voice",
                video_note=len(messages) == 1 and is_video_note(messages[0]),
                supports_streaming=any(media_type(message) == "video" for message in messages),
            )
            return sent if isinstance(sent, list) else [sent]

    async def _on_edit(self, event: events.MessageEdited.Event) -> None:
        message = event.message
        if message.out or message.grouped_id:
            return
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT d.id AS delivery_id, d.destination_message_id, d.mode,
                       d.caption_prefix, d.caption_suffix, d.destination_telegram_id
                FROM deliveries d
                WHERE d.source_telegram_id = ? AND d.source_message_id = ?
                  AND d.destination_message_id IS NOT NULL
                """,
                (str(event.chat_id), message.id),
            ).fetchall()

        for row in rows:
            if row["mode"] == "forward":
                self._record_edit_error(
                    row["delivery_id"],
                    "Native forwarded copies cannot be edited; use copy mode to sync edits.",
                )
                continue
            try:
                await self.telegram.require_client().edit_message(
                    int(row["destination_telegram_id"]),
                    int(row["destination_message_id"]),
                    f"{row['caption_prefix']}{message.message or ''}{row['caption_suffix']}",
                )
                self._record_edit_success(row["delivery_id"])
            except Exception as error:
                logger.exception("Could not sync Telegram edit for delivery %s", row["delivery_id"])
                self._record_edit_error(row["delivery_id"], safe_error(error))

    def _record(
        self,
        rule: Any,
        source_message_id: int,
        destination_message_id: int | None,
        status: str,
        error: str | None,
    ) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO deliveries
                    (rule_id, source_message_id, destination_message_id,
                     source_telegram_id, destination_telegram_id, mode,
                     caption_prefix, caption_suffix, status, error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id, source_message_id) DO UPDATE SET
                    destination_message_id = COALESCE(
                        excluded.destination_message_id, deliveries.destination_message_id
                    ),
                    source_telegram_id = excluded.source_telegram_id,
                    destination_telegram_id = excluded.destination_telegram_id,
                    mode = excluded.mode,
                    caption_prefix = excluded.caption_prefix,
                    caption_suffix = excluded.caption_suffix,
                    status = excluded.status,
                    error = excluded.error,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    rule["id"], source_message_id, destination_message_id,
                    rule["source_telegram_id"], rule["destination_telegram_id"],
                    rule["mode"], rule["caption_prefix"], rule["caption_suffix"],
                    status, error,
                ),
            )

    def _record_edit_error(self, delivery_id: int, error: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE deliveries SET status = 'edit_failed', error = ?,
                    updated_at = CURRENT_TIMESTAMP WHERE id = ?
                """,
                (error[:1000], delivery_id),
            )

    def _record_edit_success(self, delivery_id: int) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE deliveries SET status = 'sent', error = NULL,
                    updated_at = CURRENT_TIMESTAMP WHERE id = ?
                """,
                (delivery_id,),
            )


def media_type(message: Any) -> str:
    if not message.media:
        return "text"
    if getattr(message, "photo", None):
        return "photo"
    if getattr(message, "sticker", None):
        return "sticker"
    document = getattr(message, "document", None)
    if document:
        for attribute in document.attributes:
            if isinstance(attribute, types.DocumentAttributeVideo):
                return "video"
            if isinstance(attribute, types.DocumentAttributeAudio):
                return "voice" if attribute.voice else "audio"
        return "document"
    return "other"


def is_video_note(message: Any) -> bool:
    document = getattr(message, "document", None)
    if not document:
        return False
    return any(
        isinstance(attribute, types.DocumentAttributeVideo) and attribute.round_message
        for attribute in document.attributes
    )


def safe_error(error: Exception) -> str:
    return f"{type(error).__name__}: {str(error)[:900]}"
