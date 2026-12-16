from __future__ import annotations

import json

from tg_fetch.formatter import format_digest, format_records
from tg_fetch.models import MediaItem, MessageRecord, ReplyInfo, SenderInfo
from tg_fetch.redactor import redact_text


def test_redact_text_secrets():
    sample = (
        "AWS=AKIAIOSFODNN7EXAMPLE\n"
        "OPENAI=sk-proj-1234567890abcdefghijklmnop\n"
        "BOT=123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefg\n"
        "DB=postgresql://admin:supersecret@db.example.com:5432/app\n"
        "JWT=Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature123456\n"
        "API_HASH=deadbeef1234567890\n"
        "SAFE_KEY=placeholder\n"
    )
    redacted, count = redact_text(sample, msg_id=42)
    assert count >= 6
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "sk-proj-1234567890" not in redacted
    assert "supersecret" not in redacted
    assert "deadbeef1234567890" not in redacted
    assert "placeholder" in redacted
    assert "msg #42" in redacted


def test_formatter_outputs_and_wrapping():
    rec = MessageRecord(
        id=101,
        chat_id=-1001234567890,
        chat_name="acme-eng",
        topic_id=1,
        topic_name="General",
        date_iso="2026-12-16T14:22:05+00:00",
        date_ts=1797430925.0,
        sender=SenderInfo(id=7, name="Alice Chen", username="alice"),
        reply_to=ReplyInfo(id=99, sender="Bob", snippet="Is the staging deploy ready?"),
        reactions={"👍": 2},
        text="Done! Key is AKIAIOSFODNN7EXAMPLE",
        media=[MediaItem(type="photo", path="/tmp/101.jpg", width=1280, height=720)],
        link="https://t.me/c/1234567890/1/101",
    )

    md = format_records([rec], fmt="md", redact_secrets=True, untrusted_wrap=True, group_by="topic")
    assert "<untrusted_telegram_data" in md
    assert "AKIAIOSFODNN7EXAMPLE" not in md
    assert "[#101](https://t.me/c/1234567890/1/101)" in md
    assert "## General (#1)" in md
    assert "Reply #99" in md

    js = json.loads(format_records([rec], fmt="json", redact_secrets=True))
    assert js[0]["redacted_secrets"] == 1
    assert "REDACTED" in js[0]["text"]

    dig = format_digest([rec], group_by="topic", redact_secrets=True)
    assert "## Digest (1 messages, #101..#101)" in dig
    assert "Redacted secrets: 1" in dig
