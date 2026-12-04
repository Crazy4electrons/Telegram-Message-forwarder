from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from telethon import TelegramClient, types, utils
from telethon.errors import SessionPasswordNeededError
from telethon.tl.functions.messages import EditExportedChatInviteRequest, ExportChatInviteRequest

from app.config import Settings

logger = logging.getLogger(__name__)


class TelegramService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.session_path = settings.data_dir / "telegram"
        self.client: TelegramClient | None = None
        self.phone: str | None = None
        self.phone_code_hash: str | None = None
        self.password_required = False
        self._authorized = False
        self.connection_error: str | None = None
        self.engine: Any = None

    @property
    def authorized(self) -> bool:
        return bool(self._authorized and self.client and self.client.is_connected())

    @property
    def configured(self) -> bool:
        return bool(self.settings.telegram_api_id and self.settings.telegram_api_hash)

    def set_engine(self, engine: Any) -> None:
        self.engine = engine

    async def initialize(self) -> None:
        self.settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.settings.data_dir, 0o700)
        except OSError:
            logger.warning("Could not restrict permissions on Telegram data directory %s", self.settings.data_dir)
        if not self.configured or not Path(f"{self.session_path}.session").exists():
            return
        client = self._new_client()
        try:
            await client.connect()
            authorized = await client.is_user_authorized()
        except (OSError, TimeoutError) as error:
            self.connection_error = f"{type(error).__name__}: {error}"
            logger.exception("Could not reconnect the saved Telegram session")
            if client.is_connected():
                await client.disconnect()
            return
        self._secure_session_file()
        if authorized:
            self.client = client
            self._authorized = True
            if self.engine:
                self.engine.attach()
        else:
            await client.disconnect()

    async def begin_login(self, phone: str) -> None:
        if self.client:
            if self.client.is_connected():
                await self.client.disconnect()
            if self.engine:
                self.engine.attached = False
        client = self._require_api_config()
        self.client = client
        self._authorized = False
        await client.connect()
        self.connection_error = None
        self.phone = phone.strip()
        sent = await client.send_code_request(self.phone)
        self.phone_code_hash = sent.phone_code_hash
        self.password_required = False
        self._secure_session_file()

    async def complete_login(self, code: str) -> bool:
        if not self.client or not self.phone or not self.phone_code_hash:
            raise RuntimeError("Start Telegram login before submitting the code.")
        try:
            await self.client.sign_in(
                self.phone,
                code.strip(),
                phone_code_hash=self.phone_code_hash,
            )
        except SessionPasswordNeededError:
            self.password_required = True
            return False
        self.password_required = False
        self._authorized = True
        self.phone = None
        self.phone_code_hash = None
        self._secure_session_file()
        if self.engine:
            self.engine.attach()
        return True

    async def complete_password(self, password: str) -> None:
        if not self.client or not self.password_required:
            raise RuntimeError("A Telegram 2FA password was not requested.")
        await self.client.sign_in(password=password)
        self.password_required = False
        self._authorized = True
        self.phone = None
        self.phone_code_hash = None
        self._secure_session_file()
        if self.engine:
            self.engine.attach()

    async def close(self) -> None:
        if self.client and self.client.is_connected():
            await self.client.disconnect()
        self.client = None
        self._authorized = False

    async def logout(self) -> None:
        if self.client and self.client.is_connected():
            await self.client.log_out()
            await self.client.disconnect()
        if self.engine:
            self.engine.attached = False
        self.client = None
        self._authorized = False
        self.phone = None
        self.phone_code_hash = None
        self.password_required = False
        session_file = Path(f"{self.session_path}.session")
        if session_file.exists():
            session_file.unlink()

    async def resolve_channel(self, identifier: str) -> dict[str, str]:
        client = self.require_client()
        value: str | int = identifier.strip()
        if value.lstrip("-").isdigit():
            value = int(value)
        entity = await client.get_entity(value)
        if not isinstance(entity, (types.Channel, types.Chat)):
            raise ValueError("That Telegram account is not a channel or group.")
        return {
            "telegram_id": str(utils.get_peer_id(entity)),
            "title": entity.title,
            "username": getattr(entity, "username", None) or "",
        }

    async def list_channels(self) -> list[dict[str, str]]:
        client = self.require_client()
        channels: list[dict[str, str]] = []
        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            if not isinstance(entity, (types.Channel, types.Chat)):
                continue
            channels.append(
                {
                    "telegram_id": str(utils.get_peer_id(entity)),
                    "title": entity.title,
                    "username": getattr(entity, "username", None) or "",
                }
            )
        return channels

    async def create_invite_link(
        self,
        telegram_id: str,
        expire_hours: int,
        usage_limit: int | None,
    ) -> tuple[str, str | None]:
        client = self.require_client()
        entity = await client.get_entity(int(telegram_id))
        expires_at: datetime | None = None
        if expire_hours:
            expires_at = datetime.now(timezone.utc) + timedelta(hours=expire_hours)
        result = await client(
            ExportChatInviteRequest(
                peer=entity,
                expire_date=expires_at,
                usage_limit=usage_limit,
            )
        )
        return result.link, expires_at.isoformat() if expires_at else None

    async def revoke_invite_link(self, telegram_id: str, link: str) -> None:
        client = self.require_client()
        entity = await client.get_entity(int(telegram_id))
        await client(EditExportedChatInviteRequest(peer=entity, link=link, revoked=True))

    def require_client(self) -> TelegramClient:
        if not self.authorized:
            raise RuntimeError("Connect a Telegram account before using this feature.")
        return self.client

    def _require_api_config(self) -> TelegramClient:
        if not self.configured:
            raise RuntimeError("Set TELEGRAM_API_ID and TELEGRAM_API_HASH in .env first.")
        self.settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self._new_client()

    def _new_client(self) -> TelegramClient:
        assert self.settings.telegram_api_id is not None
        assert self.settings.telegram_api_hash is not None
        return TelegramClient(
            str(self.session_path),
            self.settings.telegram_api_id,
            self.settings.telegram_api_hash,
        )

    def _secure_session_file(self) -> None:
        session_file = Path(f"{self.session_path}.session")
        if session_file.exists():
            try:
                os.chmod(session_file, 0o600)
            except OSError:
                logger.warning("Could not restrict permissions on Telegram session file %s", session_file)
