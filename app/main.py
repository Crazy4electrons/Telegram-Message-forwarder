from __future__ import annotations

import hmac
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware

from app.config import Settings
from app.db import Database
from app.forwarding import ForwardingEngine
from app.rules import normalize_media_types
from app.telegram import TelegramService

BASE_DIR = Path(__file__).resolve().parent
settings = Settings.from_env()
settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
settings.data_dir.chmod(0o700)
secret_file = settings.data_dir / "cookie-secret"
if secret_file.exists():
    cookie_secret = secret_file.read_text(encoding="utf-8").strip()
else:
    cookie_secret = secrets.token_urlsafe(48)
    secret_file.write_text(cookie_secret, encoding="utf-8")
if not cookie_secret:
    raise RuntimeError(f"Cookie signing key at {secret_file} is empty.")
secret_file.chmod(0o600)


class DashboardAuthenticationMiddleware:
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        session = scope.get("session", {})
        if (
            path not in {"/login", "/health"}
            and not path.startswith("/static/")
            and not session.get("authenticated")
        ):
            response = RedirectResponse("/login", status_code=303)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def __init__(self, app):
        self.app = app


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    if not settings.dashboard_password:
        raise RuntimeError("Set DASHBOARD_PASSWORD in .env before starting the dashboard.")
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    database = Database(settings.data_dir / "forwarder.sqlite3")
    database.initialize()
    telegram = TelegramService(settings)
    engine = ForwardingEngine(database, telegram)
    telegram.set_engine(engine)
    await telegram.initialize()
    app.state.settings = settings
    app.state.database = database
    app.state.telegram = telegram
    app.state.engine = engine
    try:
        yield
    finally:
        await telegram.close()


app = FastAPI(
    title="Telegram Message Forwarder",
    lifespan=lifespan,
    middleware=[
        Middleware(SessionMiddleware, secret_key=cookie_secret, session_cookie="forwarder_session",
                   same_site="strict", https_only=settings.cookie_secure, max_age=12 * 60 * 60),
        Middleware(DashboardAuthenticationMiddleware),
    ],
)
app.state.settings = settings
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


def csrf_for(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def verify_csrf(request: Request, token: str) -> None:
    expected = request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(expected, token):
        raise HTTPException(status_code=403, detail="Invalid form token. Reload the page and try again.")


def page(request: Request, template: str, **context):
    from fastapi.templating import Jinja2Templates

    templates = Jinja2Templates(directory=BASE_DIR / "templates")
    return templates.TemplateResponse(
        request=request,
        name=template,
        context={"csrf": csrf_for(request), **context},
    )


def flash_redirect(path: str, key: str, message: str) -> RedirectResponse:
    return RedirectResponse(f"{path}?{key}={quote(message, safe='')}", status_code=303)


def validate_rule_settings(
    mode: str,
    media_types: str,
    quiet_start: str,
    quiet_end: str,
    timezone: str,
) -> str:
    if mode not in {"copy", "forward"}:
        raise ValueError("Choose copy or native forward mode.")
    if bool(quiet_start) != bool(quiet_end):
        raise ValueError("Set both quiet-hours times, or leave both empty.")
    if quiet_start:
        datetime.strptime(quiet_start, "%H:%M")
        datetime.strptime(quiet_end, "%H:%M")
    try:
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"Unknown timezone: {timezone}") from error
    return normalize_media_types(media_types)


def get_state(request: Request):
    return request.app.state


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str | None = None):
    return page(request, "login.html", error=error)


@app.post("/login")
async def login(
    request: Request,
    password: str = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    expected = request.app.state.settings.dashboard_password or ""
    if not hmac.compare_digest(password.encode(), expected.encode()):
        return page(request, "login.html", error="Incorrect dashboard password.")
    request.session.clear()
    request.session["authenticated"] = True
    request.session["csrf"] = secrets.token_urlsafe(32)
    return RedirectResponse("/", status_code=303)


@app.post("/logout")
async def logout(request: Request, csrf: str = Form(...)):
    verify_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, notice: str | None = None, error: str | None = None):
    state = get_state(request)
    with state.database.connect() as connection:
        counts = {
            "sources": connection.execute(
                "SELECT COUNT(*) FROM channels WHERE is_source = 1"
            ).fetchone()[0],
            "destinations": connection.execute(
                "SELECT COUNT(*) FROM channels WHERE is_destination = 1"
            ).fetchone()[0],
            "rules": connection.execute("SELECT COUNT(*) FROM rules WHERE enabled = 1").fetchone()[0],
            "deliveries": connection.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0],
        }
        recent = connection.execute(
            """
            SELECT d.*, s.title AS source_title, dest.title AS destination_title
            FROM deliveries d JOIN rules r ON r.id = d.rule_id
            JOIN channels s ON s.id = r.source_channel_id
            JOIN channels dest ON dest.id = r.destination_channel_id
            ORDER BY d.created_at DESC LIMIT 8
            """
        ).fetchall()
    telegram = state.telegram
    status = (
        "Connected" if telegram.authorized
        else "API credentials missing" if not telegram.configured
        else "Login code sent" if telegram.phone_code_hash
        else "Connection unavailable" if telegram.connection_error
        else "Not connected"
    )
    return page(
        request, "dashboard.html", counts=counts, recent=recent, telegram_status=status,
        notice=notice, error=error,
    )


@app.get("/telegram", response_class=HTMLResponse)
async def telegram_page(request: Request, notice: str | None = None, error: str | None = None):
    state = get_state(request)
    telegram = state.telegram
    status = (
        "Connected to Telegram" if telegram.authorized
        else "API credentials are missing" if not telegram.configured
        else "Waiting for the Telegram login code" if telegram.phone_code_hash
        else "Connection unavailable" if telegram.connection_error
        else "Not connected"
    )
    return page(
        request,
        "telegram.html",
        status=status,
        configured=telegram.configured,
        authorized=telegram.authorized,
        password_required=telegram.password_required,
        connection_error=telegram.connection_error,
        notice=notice,
        error=error,
    )


@app.post("/telegram/start")
async def telegram_start(
    request: Request,
    phone: str = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    try:
        await request.app.state.telegram.begin_login(phone)
    except Exception as error:
        return flash_redirect("/telegram", "error", str(error))
    return flash_redirect("/telegram", "notice", "Telegram sent a login code.")


@app.post("/telegram/code")
async def telegram_code(
    request: Request,
    code: str = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    try:
        authorized = await request.app.state.telegram.complete_login(code)
    except Exception as error:
        return flash_redirect("/telegram", "error", str(error))
    if not authorized:
        return flash_redirect("/telegram", "notice", "Enter your Telegram 2FA password.")
    return flash_redirect("/telegram", "notice", "Telegram account connected.")


@app.post("/telegram/password")
async def telegram_password(
    request: Request,
    password: str = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    try:
        await request.app.state.telegram.complete_password(password)
    except Exception as error:
        return flash_redirect("/telegram", "error", str(error))
    return flash_redirect("/telegram", "notice", "Telegram account connected.")


@app.post("/telegram/disconnect")
async def telegram_disconnect(request: Request, csrf: str = Form(...)):
    verify_csrf(request, csrf)
    try:
        await request.app.state.telegram.logout()
        request.app.state.engine.attached = False
    except Exception as error:
        return flash_redirect("/telegram", "error", str(error))
    return flash_redirect("/telegram", "notice", "Telegram account disconnected.")


@app.get("/channels", response_class=HTMLResponse)
async def channels_page(request: Request, notice: str | None = None, error: str | None = None):
    state = get_state(request)
    with state.database.connect() as connection:
        channels = connection.execute("SELECT * FROM channels ORDER BY title").fetchall()
    return page(request, "channels.html", channels=channels, notice=notice, error=error)


@app.get("/channels/discover", response_class=HTMLResponse)
async def discover_channels(request: Request, error: str | None = None):
    try:
        channels = await request.app.state.telegram.list_channels()
    except Exception as exception:
        return page(request, "discover.html", channels=[], error=str(exception))
    return page(request, "discover.html", channels=channels, error=error)


@app.post("/channels/add")
async def add_channel(
    request: Request,
    identifier: str = Form(...),
    role: str = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    if role not in {"source", "destination"}:
        raise HTTPException(status_code=400, detail="Choose a source or destination role.")
    try:
        channel = await request.app.state.telegram.resolve_channel(identifier)
    except Exception as error:
        return flash_redirect("/channels", "error", str(error))
    is_source, is_destination = int(role == "source"), int(role == "destination")
    with request.app.state.database.connect() as connection:
        connection.execute(
            """
            INSERT INTO channels (telegram_id, title, username, is_source, is_destination)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                title = excluded.title,
                username = excluded.username,
                is_source = max(channels.is_source, excluded.is_source),
                is_destination = max(channels.is_destination, excluded.is_destination)
            """,
            (
                channel["telegram_id"], channel["title"], channel["username"],
                is_source, is_destination,
            ),
        )
    return flash_redirect("/channels", "notice", f"Added {channel['title']} as a {role}.")


@app.post("/channels/role")
async def change_channel_role(
    request: Request,
    channel_id: int = Form(...),
    role: str = Form(...),
    action: str = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    if role not in {"source", "destination"} or action not in {"add", "remove"}:
        raise HTTPException(status_code=400, detail="Invalid channel action.")
    column = "is_source" if role == "source" else "is_destination"
    value = int(action == "add")
    with request.app.state.database.connect() as connection:
        updated = connection.execute(
            f"UPDATE channels SET {column} = ? WHERE id = ?", (value, channel_id)
        )
        if not updated.rowcount:
            return flash_redirect("/channels", "error", "Channel not found.")
        connection.execute(
            "DELETE FROM channels WHERE id = ? AND is_source = 0 AND is_destination = 0",
            (channel_id,),
        )
    return flash_redirect("/channels", "notice", f"Updated channel {role} configuration.")


@app.get("/rules", response_class=HTMLResponse)
async def rules_page(request: Request, notice: str | None = None, error: str | None = None):
    state = get_state(request)
    with state.database.connect() as connection:
        rules = connection.execute(
            """
            SELECT r.*, s.title AS source_title, d.title AS destination_title
            FROM rules r JOIN channels s ON s.id = r.source_channel_id
            JOIN channels d ON d.id = r.destination_channel_id
            ORDER BY r.id DESC
            """
        ).fetchall()
        sources = connection.execute(
            "SELECT id, title FROM channels WHERE is_source = 1 ORDER BY title"
        ).fetchall()
        destinations = connection.execute(
            "SELECT id, title FROM channels WHERE is_destination = 1 ORDER BY title"
        ).fetchall()
    return page(
        request, "rules.html", rules=rules, sources=sources,
        destinations=destinations, notice=notice, error=error,
    )


@app.post("/rules/add")
async def add_rule(
    request: Request,
    source_id: int = Form(...),
    destination_id: int = Form(...),
    mode: str = Form(...),
    include_keywords: str = Form(""),
    exclude_keywords: str = Form(""),
    media_types: str = Form("all"),
    caption_prefix: str = Form(""),
    caption_suffix: str = Form(""),
    quiet_start: str = Form(""),
    quiet_end: str = Form(""),
    timezone: str = Form("UTC"),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    try:
        media_types = validate_rule_settings(mode, media_types, quiet_start, quiet_end, timezone)
    except ValueError as error:
        return flash_redirect("/rules", "error", f"Invalid rule setting: {error}")
    if mode == "forward" and (caption_prefix or caption_suffix):
        return flash_redirect("/rules", "error", "Caption prefix and suffix are available in copy mode only.")
    if source_id == destination_id:
        return flash_redirect("/rules", "error", "A source and destination must be different channels.")
    with request.app.state.database.connect() as connection:
        source = connection.execute(
            "SELECT id FROM channels WHERE id = ? AND is_source = 1", (source_id,)
        ).fetchone()
        destination = connection.execute(
            "SELECT id FROM channels WHERE id = ? AND is_destination = 1", (destination_id,)
        ).fetchone()
        if not source or not destination:
            return flash_redirect("/rules", "error", "Select a configured source and destination channel.")
        connection.execute(
            """
            INSERT INTO rules (
                source_channel_id, destination_channel_id, mode,
                include_keywords, exclude_keywords, media_types,
                caption_prefix, caption_suffix, quiet_start, quiet_end, timezone
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_id, destination_id, mode, include_keywords.strip(),
                exclude_keywords.strip(), media_types, caption_prefix,
                caption_suffix, quiet_start or None, quiet_end or None, timezone,
            ),
        )
    return flash_redirect("/rules", "notice", "Rule created disabled. Review and enable it when ready.")


@app.get("/rules/{rule_id}/edit", response_class=HTMLResponse)
async def edit_rule_page(request: Request, rule_id: int, error: str | None = None):
    with request.app.state.database.connect() as connection:
        rule = connection.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        sources = connection.execute(
            "SELECT id, title FROM channels WHERE is_source = 1 ORDER BY title"
        ).fetchall()
        destinations = connection.execute(
            "SELECT id, title FROM channels WHERE is_destination = 1 ORDER BY title"
        ).fetchall()
    if not rule:
        return flash_redirect("/rules", "error", "Rule not found.")
    return page(
        request, "rule_edit.html", rule=rule, sources=sources,
        destinations=destinations, error=error,
    )


@app.post("/rules/update")
async def update_rule(
    request: Request,
    rule_id: int = Form(...),
    source_id: int = Form(...),
    destination_id: int = Form(...),
    mode: str = Form(...),
    include_keywords: str = Form(""),
    exclude_keywords: str = Form(""),
    media_types: str = Form("all"),
    caption_prefix: str = Form(""),
    caption_suffix: str = Form(""),
    quiet_start: str = Form(""),
    quiet_end: str = Form(""),
    timezone: str = Form("UTC"),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    try:
        media_types = validate_rule_settings(mode, media_types, quiet_start, quiet_end, timezone)
    except ValueError as error:
        return flash_redirect(f"/rules/{rule_id}/edit", "error", f"Invalid rule setting: {error}")
    if mode == "forward" and (caption_prefix or caption_suffix):
        return flash_redirect(
            f"/rules/{rule_id}/edit",
            "error",
            "Caption prefix and suffix are available in copy mode only.",
        )
    if source_id == destination_id:
        return flash_redirect(
            f"/rules/{rule_id}/edit",
            "error",
            "A source and destination must be different channels.",
        )
    with request.app.state.database.connect() as connection:
        source = connection.execute(
            "SELECT id FROM channels WHERE id = ? AND is_source = 1", (source_id,)
        ).fetchone()
        destination = connection.execute(
            "SELECT id FROM channels WHERE id = ? AND is_destination = 1", (destination_id,)
        ).fetchone()
        if not source or not destination:
            return flash_redirect(
                f"/rules/{rule_id}/edit",
                "error",
                "Select a configured source and destination channel.",
            )
        updated = connection.execute(
            """
            UPDATE rules SET
                source_channel_id = ?, destination_channel_id = ?, mode = ?,
                include_keywords = ?, exclude_keywords = ?, media_types = ?,
                caption_prefix = ?, caption_suffix = ?, quiet_start = ?,
                quiet_end = ?, timezone = ?
            WHERE id = ?
            """,
            (
                source_id, destination_id, mode, include_keywords.strip(),
                exclude_keywords.strip(), media_types, caption_prefix,
                caption_suffix, quiet_start or None, quiet_end or None,
                timezone, rule_id,
            ),
        )
        if not updated.rowcount:
            return flash_redirect(f"/rules/{rule_id}/edit", "error", "Rule not found.")
    return flash_redirect("/rules", "notice", "Rule updated.")


@app.post("/rules/toggle")
async def toggle_rule(
    request: Request,
    rule_id: int = Form(...),
    enabled: int = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    if enabled not in {0, 1}:
        raise HTTPException(status_code=400, detail="Invalid rule state.")
    with request.app.state.database.connect() as connection:
        updated = connection.execute("UPDATE rules SET enabled = ? WHERE id = ?", (enabled, rule_id))
        if not updated.rowcount:
            return flash_redirect("/rules", "error", "Rule not found.")
    return flash_redirect("/rules", "notice", "Rule state updated.")


@app.post("/rules/delete")
async def delete_rule(request: Request, rule_id: int = Form(...), csrf: str = Form(...)):
    verify_csrf(request, csrf)
    with request.app.state.database.connect() as connection:
        deleted = connection.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
        if not deleted.rowcount:
            return flash_redirect("/rules", "error", "Rule not found.")
    return flash_redirect("/rules", "notice", "Rule deleted.")


@app.get("/invites", response_class=HTMLResponse)
async def invites_page(request: Request, notice: str | None = None, error: str | None = None):
    with request.app.state.database.connect() as connection:
        channels = connection.execute(
            "SELECT id, title FROM channels WHERE is_destination = 1 ORDER BY title"
        ).fetchall()
        links = connection.execute(
            """
            SELECT i.*, c.title AS channel_title FROM invite_links i
            JOIN channels c ON c.id = i.destination_channel_id
            ORDER BY i.created_at DESC LIMIT 100
            """
        ).fetchall()
    return page(request, "invites.html", channels=channels, links=links, notice=notice, error=error)


@app.post("/invites/create")
async def create_invite(
    request: Request,
    channel_id: int = Form(...),
    expire_hours: int = Form(...),
    usage_limit: str = Form(""),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    if not 0 <= expire_hours <= 8760:
        return flash_redirect("/invites", "error", "Expiration must be between 0 and 8760 hours.")
    try:
        use_limit = int(usage_limit) if usage_limit.strip() else None
    except ValueError:
        return flash_redirect("/invites", "error", "Usage limit must be a whole number.")
    if use_limit is not None and not 1 <= use_limit <= 99999:
        return flash_redirect("/invites", "error", "Usage limit must be between 1 and 99999.")
    with request.app.state.database.connect() as connection:
        channel = connection.execute(
            "SELECT * FROM channels WHERE id = ? AND is_destination = 1", (channel_id,)
        ).fetchone()
    if not channel:
        return flash_redirect("/invites", "error", "Choose a configured destination channel.")
    try:
        url, expires_at = await request.app.state.telegram.create_invite_link(
            channel["telegram_id"], expire_hours, use_limit
        )
    except Exception as error:
        return flash_redirect("/invites", "error", str(error))
    with request.app.state.database.connect() as connection:
        connection.execute(
            """
            INSERT INTO invite_links
                (destination_channel_id, invite_url, expires_at, usage_limit)
            VALUES (?, ?, ?, ?)
            """,
            (channel_id, url, expires_at, use_limit),
        )
    return flash_redirect("/invites", "notice", "Invite link created.")


@app.post("/invites/revoke")
async def revoke_invite(
    request: Request,
    invite_id: int = Form(...),
    csrf: str = Form(...),
):
    verify_csrf(request, csrf)
    with request.app.state.database.connect() as connection:
        invite = connection.execute(
            """
            SELECT i.*, c.telegram_id FROM invite_links i
            JOIN channels c ON c.id = i.destination_channel_id WHERE i.id = ?
            """,
            (invite_id,),
        ).fetchone()
    if not invite or invite["revoked_at"]:
        return flash_redirect("/invites", "error", "Invite link was not found or is already revoked.")
    try:
        await request.app.state.telegram.revoke_invite_link(invite["telegram_id"], invite["invite_url"])
    except Exception as error:
        return flash_redirect("/invites", "error", str(error))
    with request.app.state.database.connect() as connection:
        connection.execute(
            "UPDATE invite_links SET revoked_at = CURRENT_TIMESTAMP WHERE id = ?",
            (invite_id,),
        )
    return flash_redirect("/invites", "notice", "Invite link revoked.")


@app.get("/deliveries", response_class=HTMLResponse)
async def deliveries_page(request: Request):
    with request.app.state.database.connect() as connection:
        deliveries = connection.execute(
            """
            SELECT d.*, r.mode, s.title AS source_title, c.title AS destination_title
            FROM deliveries d JOIN rules r ON r.id = d.rule_id
            JOIN channels s ON s.id = r.source_channel_id
            JOIN channels c ON c.id = r.destination_channel_id
            ORDER BY d.created_at DESC LIMIT 250
            """
        ).fetchall()
    return page(request, "deliveries.html", deliveries=deliveries)
