import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.telegram import TelegramService


class FakeClient:
    def __init__(self):
        self.connected = False
        self.signed_in = False

    async def connect(self):
        self.connected = True

    def is_connected(self):
        return self.connected

    async def send_code_request(self, phone):
        return SimpleNamespace(phone_code_hash="code-hash")

    async def sign_in(self, *args, **kwargs):
        self.signed_in = True


def test_login_code_does_not_authorize_before_code_is_verified(tmp_path, monkeypatch):
    settings = Settings(
        data_dir=tmp_path,
        dashboard_password="test-password",
        telegram_api_id=1234,
        telegram_api_hash="api-hash",
        host="127.0.0.1",
        port=8000,
        cookie_secure=False,
    )
    service = TelegramService(settings)
    fake_client = FakeClient()
    monkeypatch.setattr(service, "_new_client", lambda: fake_client)

    async def verify_login():
        await service.begin_login("+15551234567")
        assert fake_client.connected
        assert not service.authorized
        with pytest.raises(RuntimeError, match="Connect a Telegram account"):
            service.require_client()

        assert await service.complete_login("12345")
        assert service.authorized

    asyncio.run(verify_login())
