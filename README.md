# Telegram Message Forwarder

A local-first dashboard for forwarding messages from Telegram channels you can
access to destination channels you manage. It uses a Telegram **user account**
through MTProto, so Telegram may ask for a login code and 2FA password.

## Features

- Multiple source and destination channels with per-source routing rules
- Native forwarding or copy/repost mode
- Text, photo, document, video, voice/audio, and grouped-media forwarding
- Keyword and media-type filters, quiet hours, and caption prefix/suffix
- Source edit synchronization for copy-mode deliveries
- Expiring destination invite links with optional usage limits
- Delivery history and an authenticated, single-operator dashboard

## Requirements

- [uv](https://docs.astral.sh/uv/)
- Python 3.11+
- Telegram API credentials from [my.telegram.org](https://my.telegram.org)
- Access to each configured source and admin permissions in destination
  channels (invite-link creation requires invite-user permissions)

## Run locally

```sh
uv sync --extra dev
cp .env.example .env
```

Edit `.env`: set a long, unique `DASHBOARD_PASSWORD` and your
`TELEGRAM_API_ID` / `TELEGRAM_API_HASH`. Then start the app:

```sh
uv run python -m app
```

Open <http://127.0.0.1:8000>. `APP_HOST` and `APP_PORT` configure the bind
address and port; the dashboard binds to localhost by default.
For remote access, put it behind HTTPS and a trusted reverse proxy, set
`COOKIE_SECURE=true`, and restrict network access. Do not expose it directly to
the public internet.

On first use, open **Telegram** in the dashboard and complete the login code and
2FA prompts. Add source/destination channels by username or numeric ID, or use
the channel discovery list. Rules start disabled; enable a rule after reviewing
its destination and filters.

## Session and data security

SQLite configuration/history and the Telethon login session are stored under
`APP_DATA_DIR` (default: `data/`). Keep this directory private and backed up
securely. The session can act as your Telegram account. It is excluded from
version control; never share it or include it in support logs. Revoke the
session from Telegram's **Devices** screen if it is exposed.

## Behavior and limitations

- Native forwarding preserves Telegram's source attribution. Telegram does not
  let this app edit a native forwarded copy after the source changes. Choose
  copy mode for edit synchronization.
- Edits synchronize the text/caption of previously copied messages. Replacing
  already-forwarded media is subject to Telegram API limitations.
- Native forwarding best preserves Telegram message types and attribution.
  Copy mode re-uploads media; special types that Telegram does not allow the
  app to recreate (for example some polls or stickers) may fail and will be
  reported in delivery history.
- Telegram permissions and protected-content restrictions can prevent
  forwarding, copying, or creating invite links. Failures are recorded in
  delivery history instead of being silently ignored.
- The app only monitors channels configured by the operator and does not
  bypass access restrictions.
- Rules process new messages received while enabled; historical messages are
  not backfilled.

## Checks

```sh
uv run --extra dev pytest
```
