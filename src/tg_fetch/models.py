from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ChatInfo:
    chat_id: int
    name: str
    kind: str  # group | supergroup | channel | dm | bot
    username: str | None = None
    is_forum: bool = False
    migrated_to: int | None = None
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TopicInfo:
    chat_id: int
    topic_id: int
    title: str
    closed: bool = False
    pinned: bool = False
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AliasInfo:
    alias: str
    chat_id: int
    topic_id: int | None = None
    note: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SenderInfo:
    id: int | None = None
    name: str = "Unknown"
    username: str | None = None
    is_bot: bool = False

    def display(self) -> str:
        if self.username:
            return f"{self.name} (@{self.username})"
        return self.name


@dataclass
class ReplyInfo:
    id: int
    sender: str | None = None
    snippet: str | None = None


@dataclass
class MediaItem:
    type: str  # photo | document | voice | video | video_note | audio | sticker
    path: str | None = None
    filename: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    preview: str | None = None
    transcript: str | None = None
    skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class MessageRecord:
    id: int
    chat_id: int
    chat_name: str
    date_iso: str
    date_ts: float
    sender: SenderInfo
    text: str = ""
    topic_id: int | None = None
    topic_name: str | None = None
    edited: bool = False
    pinned: bool = False
    reply_to: ReplyInfo | None = None
    forward_from: str | None = None
    reactions: dict[str, int] = field(default_factory=dict)
    media: list[MediaItem] = field(default_factory=list)
    link: str = ""
    redacted_secrets: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "chat_id": self.chat_id,
            "chat_name": self.chat_name,
            "topic_id": self.topic_id,
            "topic_name": self.topic_name,
            "date": self.date_iso,
            "edited": self.edited,
            "pinned": self.pinned,
            "sender": asdict(self.sender),
            "reply_to": asdict(self.reply_to) if self.reply_to else None,
            "forward_from": self.forward_from,
            "reactions": self.reactions,
            "text": self.text,
            "media": [m.to_dict() for m in self.media],
            "link": self.link,
            "redacted_secrets": self.redacted_secrets,
        }


@dataclass
class SyncTarget:
    name: str
    chat_id: int
    profile: str = "pm"
    topic_id: int | None = None
    notes_path: str = ""
    last_id: int = 0
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
