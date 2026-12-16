from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from .models import ChatInfo
from .store import Store


@dataclass(frozen=True)
class ParsedLink:
    chat_id: int | None = None
    username: str | None = None
    topic_id: int | None = None
    msg_id: int | None = None
    ambiguous_id: int | None = None
    explicit_thread: bool = False


@dataclass(frozen=True)
class ResolvedTarget:
    chat_id: int | str  # int ID, "@username", or "me"
    topic_id: int | None = None
    msg_id: int | None = None
    chat_info: ChatInfo | None = None


def parse_tg_link(raw: str) -> ParsedLink | None:
    """Parse Telegram links of all common formats:
    - https://t.me/c/<chat_id>
    - https://t.me/c/<chat_id>/<topic_or_msg_id>
    - https://t.me/c/<chat_id>/<topic_id>/<msg_id>
    - https://t.me/c/<chat_id>/<msg_id>?thread=<topic_id>
    - https://t.me/<username>
    - https://t.me/<username>/<msg_id>
    - https://t.me/<username>/<topic_id>/<msg_id>
    - https://t.me/<username>/<msg_id>?thread=<topic_id>&comment=<id>
    """
    text = raw.strip()
    if not re.match(r"^https?://(?:t\.me|telegram\.me)/", text, re.IGNORECASE):
        return None

    parsed = urlparse(text)
    qs = parse_qs(parsed.query)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None

    thread_param = qs.get("thread", [None])[0]
    topic_from_qs = int(thread_param) if thread_param and thread_param.isdigit() else None

    # Private supergroup/channel link: /c/<raw_id>/...
    if parts[0].lower() == "c":
        if len(parts) < 2 or not parts[1].isdigit():
            return None
        chat_id = int(f"-100{parts[1]}")
        if len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
            return ParsedLink(
                chat_id=chat_id,
                topic_id=topic_from_qs if topic_from_qs is not None else int(parts[2]),
                msg_id=int(parts[3]),
                explicit_thread=True,
            )
        if len(parts) == 3 and parts[2].isdigit():
            val = int(parts[2])
            if topic_from_qs is not None:
                return ParsedLink(
                    chat_id=chat_id,
                    topic_id=topic_from_qs,
                    msg_id=val,
                    explicit_thread=True,
                )
            return ParsedLink(chat_id=chat_id, ambiguous_id=val)
        return ParsedLink(chat_id=chat_id, topic_id=topic_from_qs, explicit_thread=topic_from_qs is not None)

    # Ignore invite links (+hash / joinchat)
    if parts[0].startswith("+") or parts[0].lower() == "joinchat":
        return None

    # Public username link: /<username>/...
    username = parts[0].lstrip("@")
    if len(parts) >= 3 and parts[1].isdigit() and parts[2].isdigit():
        return ParsedLink(
            username=username,
            topic_id=topic_from_qs if topic_from_qs is not None else int(parts[1]),
            msg_id=int(parts[2]),
            explicit_thread=True,
        )
    if len(parts) == 2 and parts[1].isdigit():
        val = int(parts[1])
        if topic_from_qs is not None:
            return ParsedLink(
                username=username,
                topic_id=topic_from_qs,
                msg_id=val,
                explicit_thread=True,
            )
        return ParsedLink(username=username, ambiguous_id=val)
    return ParsedLink(username=username, topic_id=topic_from_qs, explicit_thread=topic_from_qs is not None)


def resolve_topic_arg(chat_id: int | None, topic_arg: str | None, store: Store) -> int | None:
    if not topic_arg:
        return None
    raw = str(topic_arg).strip()
    if raw.isdigit():
        return int(raw)
    if chat_id is None:
        raise ValueError(f"Cannot look up topic name '{raw}' without a resolved chat_id.")
    topics = store.list_topics(chat_id)
    if not topics:
        raise ValueError(
            f"No cached topics for chat {chat_id}. Run `tg-fetch topics {chat_id}` first or pass a numeric topic ID."
        )
    q = raw.lower()
    exact = [t for t in topics if t.title.lower() == q]
    if len(exact) == 1:
        return exact[0].topic_id
    partial = [t for t in topics if q in t.title.lower()]
    if len(partial) == 1:
        return partial[0].topic_id
    if len(partial) > 1:
        options = ", ".join(f"{t.title} (#{t.topic_id})" for t in partial[:5])
        raise ValueError(f"Topic name '{raw}' matches multiple topics: {options}. Be more specific or pass a numeric ID.")
    raise ValueError(f"Topic '{raw}' not found in chat {chat_id}.")


def _dedupe_migrated_candidates(chats: list[ChatInfo]) -> list[ChatInfo]:
    """Filter out legacy basic groups when an active supergroup (-100...) has the same name."""
    active_supergroup_names = {
        c.name.strip().lower()
        for c in chats
        if c.migrated_to is None and (str(c.chat_id).startswith("-100") or c.kind in {"supergroup", "channel"})
    }
    filtered: list[ChatInfo] = []
    for c in chats:
        if c.migrated_to is not None:
            continue
        is_legacy_basic = c.chat_id < 0 and not str(c.chat_id).startswith("-100")
        if is_legacy_basic and c.name.strip().lower() in active_supergroup_names:
            continue
        filtered.append(c)
    return filtered


def resolve_target(target: str, topic_arg: str | None, store: Store) -> ResolvedTarget:
    raw = target.strip()

    # 1. Telegram URL
    link = parse_tg_link(raw)
    if link is not None:
        chat_info: ChatInfo | None = None
        chat_ref: int | str
        if link.chat_id is not None:
            chat_ref = link.chat_id
            chat_info = store.get_chat(link.chat_id)
        elif link.username:
            chat_info = store.get_chat_by_username(link.username)
            chat_ref = chat_info.chat_id if chat_info else f"@{link.username}"
        else:
            raise ValueError(f"Invalid Telegram link: {target}")

        resolved_cid = chat_info.chat_id if chat_info else (chat_ref if isinstance(chat_ref, int) else None)
        topic_id = link.topic_id
        msg_id = link.msg_id

        # Resolve ambiguous /c/<chat>/<id> or /<user>/<id>
        if link.ambiguous_id is not None:
            if topic_arg is not None:
                # Explicit --topic flag clarifies that the link ID is a message ID
                msg_id = link.ambiguous_id
            elif resolved_cid is not None:
                known_topics = store.get_topic_map(resolved_cid)
                if link.ambiguous_id in known_topics:
                    topic_id = link.ambiguous_id
                elif chat_info and chat_info.is_forum and link.ambiguous_id == 1:
                    topic_id = 1
                else:
                    msg_id = link.ambiguous_id
            else:
                msg_id = link.ambiguous_id

        if topic_arg is not None:
            topic_id = resolve_topic_arg(resolved_cid, topic_arg, store)

        return ResolvedTarget(chat_id=chat_ref, topic_id=topic_id, msg_id=msg_id, chat_info=chat_info)

    # 2. Exact alias
    alias = store.get_alias(raw)
    if alias is not None:
        chat_info = store.get_chat(alias.chat_id)
        topic_id = alias.topic_id
        if topic_arg is not None:
            topic_id = resolve_topic_arg(alias.chat_id, topic_arg, store)
        return ResolvedTarget(chat_id=alias.chat_id, topic_id=topic_id, chat_info=chat_info)

    # 3. Saved Messages
    if raw.lower() in {"me", "saved", "saved-messages"}:
        return ResolvedTarget(chat_id="me", topic_id=None)

    # 4. @username
    if raw.startswith("@") and len(raw) > 1:
        chat_info = store.get_chat_by_username(raw)
        cid = chat_info.chat_id if chat_info else raw
        topic_id = resolve_topic_arg(chat_info.chat_id if chat_info else None, topic_arg, store)
        return ResolvedTarget(chat_id=cid, topic_id=topic_id, chat_info=chat_info)

    # 5. Numeric chat ID
    if re.match(r"^-?\d+$", raw):
        cid = int(raw)
        chat_info = store.get_chat(cid)
        topic_id = resolve_topic_arg(cid, topic_arg, store)
        return ResolvedTarget(chat_id=cid, topic_id=topic_id, chat_info=chat_info)

    # 6. Fuzzy match cached chat names (deduplicating migrated groups)
    all_chats = _dedupe_migrated_candidates(store.list_chats(include_migrated=False))
    q = raw.lower()
    exact = [c for c in all_chats if c.name.strip().lower() == q]
    if len(exact) == 1:
        c = exact[0]
        return ResolvedTarget(chat_id=c.chat_id, topic_id=resolve_topic_arg(c.chat_id, topic_arg, store), chat_info=c)

    prefix = [c for c in all_chats if c.name.strip().lower().startswith(q)]
    if len(prefix) == 1:
        c = prefix[0]
        return ResolvedTarget(chat_id=c.chat_id, topic_id=resolve_topic_arg(c.chat_id, topic_arg, store), chat_info=c)

    contains = [c for c in all_chats if q in c.name.lower()]
    if len(contains) == 1:
        c = contains[0]
        return ResolvedTarget(chat_id=c.chat_id, topic_id=resolve_topic_arg(c.chat_id, topic_arg, store), chat_info=c)

    candidates = exact or prefix or contains
    if len(candidates) > 1:
        listing = "; ".join(f"{c.name} ({c.chat_id})" for c in candidates[:6])
        raise ValueError(f"Target '{target}' matches multiple chats: {listing}. Pass an exact name or chat ID.")

    raise ValueError(
        f"Chat or alias '{target}' not found in local store. Run `tg-fetch chats sync` or pass a chat ID/link."
    )


def parse_time_spec(spec: str, tz_name: str = "Asia/Ho_Chi_Minh", now: datetime | None = None) -> datetime:
    """Parse relative or absolute time spec into timezone-aware datetime."""
    tz = ZoneInfo(tz_name)
    ref = now.astimezone(tz) if now else datetime.now(tz)
    s = spec.strip().lower()

    if s == "today":
        return ref.replace(hour=0, minute=0, second=0, microsecond=0)
    if s == "yesterday":
        return (ref - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    rel = re.match(r"^(\d+)\s*([mhdw])$", s)
    if rel:
        amount = int(rel.group(1))
        unit = rel.group(2)
        delta = {
            "m": timedelta(minutes=amount),
            "h": timedelta(hours=amount),
            "d": timedelta(days=amount),
            "w": timedelta(weeks=amount),
        }[unit]
        return ref - delta

    # ISO date / datetime
    cleaned = spec.strip().replace(" ", "T")
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(
            f"Invalid time specification: '{spec}'. Supported formats: 30m, 24h, 7d, 2w, today, yesterday, YYYY-MM-DD, YYYY-MM-DDTHH:MM."
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.astimezone(tz)
    return dt


def build_message_link(
    chat_id: int,
    msg_id: int,
    username: str | None = None,
    topic_id: int | None = None,
) -> str:
    if username:
        clean_user = username.lstrip("@")
        if topic_id is not None and topic_id > 1:
            return f"https://t.me/{clean_user}/{topic_id}/{msg_id}"
        return f"https://t.me/{clean_user}/{msg_id}"

    cid_str = str(chat_id)
    if cid_str.startswith("-100"):
        raw_id = cid_str[4:]
        if topic_id is not None:
            return f"https://t.me/c/{raw_id}/{topic_id}/{msg_id}"
        return f"https://t.me/c/{raw_id}/{msg_id}"

    return ""
