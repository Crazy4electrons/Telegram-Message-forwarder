from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def matches_filters(
    text: str,
    media_type: str,
    include_keywords: str,
    exclude_keywords: str,
    media_types: str,
) -> bool:
    body = text.casefold()
    include = [item.strip().casefold() for item in include_keywords.split(",") if item.strip()]
    exclude = [item.strip().casefold() for item in exclude_keywords.split(",") if item.strip()]
    allowed = [item.strip().casefold() for item in media_types.split(",") if item.strip()]

    if include and not any(keyword in body for keyword in include):
        return False
    if any(keyword in body for keyword in exclude):
        return False
    return not allowed or "all" in allowed or media_type.casefold() in allowed


def is_quiet_now(
    now: datetime,
    quiet_start: str | None,
    quiet_end: str | None,
    timezone: str,
) -> bool:
    if not quiet_start or not quiet_end or quiet_start == quiet_end:
        return False
    local_now = now.astimezone(ZoneInfo(timezone))
    current = local_now.strftime("%H:%M")
    if quiet_start < quiet_end:
        return quiet_start <= current < quiet_end
    return current >= quiet_start or current < quiet_end


def normalize_media_types(value: str) -> str:
    allowed = {"all", "text", "photo", "video", "voice", "audio", "document", "sticker", "other"}
    values = [item.strip().casefold() for item in value.split(",") if item.strip()]
    invalid = sorted(set(values) - allowed)
    if invalid:
        raise ValueError(f"Unsupported media types: {', '.join(invalid)}")
    return ",".join(dict.fromkeys(values)) or "all"
