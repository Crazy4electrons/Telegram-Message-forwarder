from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app


def test_dashboard_requires_login_and_renders_after_authentication(tmp_path):
    app.state.settings = Settings(
        data_dir=tmp_path,
        dashboard_password="test-password",
        telegram_api_id=None,
        telegram_api_hash=None,
        host="127.0.0.1",
        port=8000,
        cookie_secure=False,
    )

    with TestClient(app) as client:
        response = client.get("/", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

        login_page = client.get("/login")
        assert login_page.status_code == 200
        token = login_page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        login_response = client.post(
            "/login",
            data={"password": "test-password", "csrf": token},
            follow_redirects=False,
        )
        assert login_response.status_code == 303
        dashboard = client.get("/")
        assert dashboard.status_code == 200
        assert "One clear view of every relay." in dashboard.text


def test_dashboard_rejects_invalid_csrf(tmp_path):
    app.state.settings = Settings(
        data_dir=tmp_path,
        dashboard_password="test-password",
        telegram_api_id=None,
        telegram_api_hash=None,
        host="127.0.0.1",
        port=8000,
        cookie_secure=False,
    )
    with TestClient(app) as client:
        login_page = client.get("/login")
        token = login_page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        client.post("/login", data={"password": "test-password", "csrf": token})
        response = client.post("/rules/toggle", data={"rule_id": 1, "enabled": 1, "csrf": "bad"})
        assert response.status_code == 403


def test_rule_can_be_created_and_edited_from_dashboard(tmp_path):
    app.state.settings = Settings(
        data_dir=tmp_path,
        dashboard_password="test-password",
        telegram_api_id=None,
        telegram_api_hash=None,
        host="127.0.0.1",
        port=8000,
        cookie_secure=False,
    )
    with TestClient(app) as client:
        login_page = client.get("/login")
        csrf = login_page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        client.post("/login", data={"password": "test-password", "csrf": csrf})

        with app.state.database.connect() as connection:
            connection.execute(
                "INSERT INTO channels (telegram_id, title, is_source) VALUES ('-10011', 'Source', 1)"
            )
            connection.execute(
                "INSERT INTO channels (telegram_id, title, is_destination) VALUES ('-10012', 'Destination', 1)"
            )

        rules_page = client.get("/rules")
        csrf = rules_page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        response = client.post(
            "/rules/add",
            data={
                "csrf": csrf,
                "source_id": "1",
                "destination_id": "2",
                "mode": "copy",
                "media_types": "text,video",
                "include_keywords": "release",
                "exclude_keywords": "",
                "caption_prefix": "Update: ",
                "caption_suffix": "",
                "quiet_start": "",
                "quiet_end": "",
                "timezone": "UTC",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        with app.state.database.connect() as connection:
            rule = connection.execute("SELECT * FROM rules").fetchone()
        assert rule["enabled"] == 0
        assert rule["media_types"] == "text,video"

        edit_page = client.get(f"/rules/{rule['id']}/edit")
        csrf = edit_page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        response = client.post(
            "/rules/update",
            data={
                "csrf": csrf,
                "rule_id": rule["id"],
                "source_id": "1",
                "destination_id": "2",
                "mode": "forward",
                "media_types": "all",
                "include_keywords": "",
                "exclude_keywords": "",
                "caption_prefix": "",
                "caption_suffix": "",
                "quiet_start": "",
                "quiet_end": "",
                "timezone": "UTC",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        with app.state.database.connect() as connection:
            updated = connection.execute("SELECT * FROM rules WHERE id = ?", (rule["id"],)).fetchone()
        assert updated["mode"] == "forward"


def test_dashboard_pages_render_without_telegram_connection(tmp_path):
    app.state.settings = Settings(
        data_dir=tmp_path,
        dashboard_password="test-password",
        telegram_api_id=None,
        telegram_api_hash=None,
        host="127.0.0.1",
        port=8000,
        cookie_secure=False,
    )
    with TestClient(app) as client:
        login_page = client.get("/login")
        csrf = login_page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        client.post("/login", data={"password": "test-password", "csrf": csrf})

        for path in ("/", "/telegram", "/channels", "/channels/discover", "/rules", "/invites", "/deliveries"):
            response = client.get(path)
            assert response.status_code == 200, path
