from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tg_fetch.models import ChatInfo, TopicInfo
from tg_fetch.resolver import (
    build_message_link,
    parse_tg_link,
    parse_time_spec,
    resolve_target,
)
from tg_fetch.store import Store


def test_parse_tg_link_variants():
    p1 = parse_tg_link("https://t.me/c/1234567890/1/2781")
    assert p1 and p1.chat_id == -1001234567890 and p1.topic_id == 1 and p1.msg_id == 2781

    p2 = parse_tg_link("https://t.me/c/1234567890/2781?thread=42")
    assert p2 and p2.chat_id == -1001234567890 and p2.topic_id == 42 and p2.msg_id == 2781

    p3 = parse_tg_link("https://t.me/c/1234567890/2781")
    assert p3 and p3.chat_id == -1001234567890 and p3.ambiguous_id == 2781 and p3.topic_id is None

    p4 = parse_tg_link("https://t.me/example_channel/99")
    assert p4 and p4.username == "example_channel" and p4.ambiguous_id == 99

    p5 = parse_tg_link("https://t.me/myforum/5/120")
    assert p5 and p5.username == "myforum" and p5.topic_id == 5 and p5.msg_id == 120

    assert parse_tg_link("https://t.me/+invitehash") is None


def test_resolve_migrated_duplicate_and_topics(tmp_path: Path):
    store = Store(tmp_path / "test.db")
    try:
        store.upsert_chats(
            [
                ChatInfo(chat_id=-5599300766, name="acme-eng", kind="group"),
                ChatInfo(chat_id=-1001234567890, name="acme-eng", kind="supergroup", is_forum=True),
                ChatInfo(chat_id=-1009999, name="Normal Group", kind="supergroup", is_forum=False),
            ]
        )
        store.upsert_topics(
            -1001234567890,
            [
                TopicInfo(chat_id=-1001234567890, topic_id=1, title="General"),
                TopicInfo(chat_id=-1001234567890, topic_id=42, title="Backend API"),
            ],
        )

        # Prefer active -100 supergroup over legacy basic group with identical name
        res = resolve_target("acme-eng", "backend", store)
        assert res.chat_id == -1001234567890
        assert res.topic_id == 42

        # Ambiguous link matching a known topic ID resolves to topic_id
        res_topic = resolve_target("https://t.me/c/1234567890/42", None, store)
        assert res_topic.topic_id == 42 and res_topic.msg_id is None

        # Ambiguous link not matching a known topic ID resolves to msg_id
        res_msg = resolve_target("https://t.me/c/1234567890/9999", None, store)
        assert res_msg.topic_id is None and res_msg.msg_id == 9999

        # Saved Messages
        res_me = resolve_target("me", None, store)
        assert res_me.chat_id == "me"

        # Alias
        store.set_alias("acme-be", -1001234567890, 42)
        res_alias = resolve_target("acme-be", None, store)
        assert res_alias.chat_id == -1001234567890 and res_alias.topic_id == 42
    finally:
        store.close()


def test_parse_time_spec_and_links():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 12, 16, 19, 30, 0, tzinfo=tz)

    dt_24h = parse_time_spec("24h", "UTC", now=now)
    assert dt_24h == datetime(2026, 12, 15, 19, 30, 0, tzinfo=tz)

    dt_today = parse_time_spec("today", "UTC", now=now)
    assert dt_today == datetime(2026, 12, 16, 0, 0, 0, tzinfo=tz)

    dt_iso = parse_time_spec("2026-12-10", "UTC", now=now)
    assert dt_iso == datetime(2026, 12, 10, 0, 0, 0, tzinfo=tz)

    with pytest.raises(ValueError):
        parse_time_spec("not-a-date", "UTC", now=now)

    assert build_message_link(-1001234567890, 2781, topic_id=1) == "https://t.me/c/1234567890/1/2781"
    assert build_message_link(-1001234567890, 2781) == "https://t.me/c/1234567890/2781"
    assert build_message_link(-100111, 55, username="mychan") == "https://t.me/mychan/55"
    assert build_message_link(-5599300766, 10) == ""
