from datetime import datetime, timezone

import pytest

from app.rules import is_quiet_now, matches_filters, normalize_media_types


def test_keyword_filters_match_any_include_and_reject_any_exclude():
    assert matches_filters("Weekly product launch", "text", "launch, update", "", "all")
    assert not matches_filters("Weekly product launch", "text", "release, update", "", "all")
    assert not matches_filters("Weekly product launch", "text", "", "launch, draft", "all")


def test_media_type_filter_is_applied_after_keywords():
    assert matches_filters("A new video", "video", "new", "", "photo,video")
    assert not matches_filters("A new video", "video", "new", "", "photo")


def test_quiet_hours_support_crossing_midnight():
    start = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)
    end = datetime(2026, 12, 4, 7, 0, tzinfo=timezone.utc)
    assert is_quiet_now(start, "22:00", "06:00", "UTC")
    assert not is_quiet_now(end, "22:00", "06:00", "UTC")


def test_quiet_hours_can_be_disabled():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    assert not is_quiet_now(now, None, None, "UTC")


def test_normalize_media_types_rejects_unknown_values():
    assert normalize_media_types("video, voice, video") == "video,voice"
    with pytest.raises(ValueError, match="Unsupported media types"):
        normalize_media_types("video, fax")
