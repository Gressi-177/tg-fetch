from __future__ import annotations

import asyncio
import fcntl
import sys
from datetime import datetime, timezone
from typing import Any, Awaitable, TypeVar

from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError
from telethon.tl import types

from .config import Settings
from .media import classify_message_media, download_media_batch
from .models import (
    ChatInfo,
    MediaItem,
    MessageRecord,
    ReplyInfo,
    SenderInfo,
    TopicInfo,
)
from .resolver import build_message_link
from .store import Store

T = TypeVar("T")


async def call_with_flood_wait(coro_factory, max_wait: int = 30, retries: int = 3):
    for attempt in range(retries):
        try:
            return await coro_factory()
        except FloodWaitError as exc:
            if exc.seconds > max_wait or attempt == retries - 1:
                raise RuntimeError(
                    f"Telegram rate limit (FloodWaitError): retry after {exc.seconds} seconds."
                ) from exc
            print(
                f"[tg-fetch] Telegram FloodWait: sleeping {exc.seconds}s...",
                file=sys.stderr,
            )
            await asyncio.sleep(exc.seconds + 1)
    raise RuntimeError("FloodWait retries exhausted")


def _get_forum_topics_request(entity: Any, offset_date: datetime | None, offset_id: int, offset_topic: int, limit: int):
    try:
        from telethon.tl.functions.messages import GetForumTopicsRequest

        return GetForumTopicsRequest(
            peer=entity,
            offset_date=offset_date,
            offset_id=offset_id,
            offset_topic=offset_topic,
            limit=limit,
        )
    except ImportError:
        from telethon.tl.functions.channels import GetForumTopicsRequest

        return GetForumTopicsRequest(
            channel=entity,
            offset_date=offset_date,
            offset_id=offset_id,
            offset_topic=offset_topic,
            limit=limit,
        )


def _entity_display_name(entity: Any) -> str:
    if entity is None:
        return "Unknown"
    title = getattr(entity, "title", None)
    if title:
        return str(title).strip()
    first = getattr(entity, "first_name", None) or ""
    last = getattr(entity, "last_name", None) or ""
    full = f"{first} {last}".strip()
    if full:
        return full
    username = getattr(entity, "username", None)
    if username:
        return f"@{username}"
    return "Unknown"


def _extract_topic_and_reply(msg: Any, is_forum: bool, forced_topic: int | None) -> tuple[int | None, int | None]:
    """Return (topic_id, real_reply_to_msg_id).
    Handles Telegram forum reply_to semantics where forum_topic=True uses reply_to_msg_id
    as the topic root unless reply_to_top_id is also set.
    """
    r = getattr(msg, "reply_to", None)
    topic_id = forced_topic
    reply_msg_id: int | None = None

    if r is not None:
        is_forum_reply = bool(getattr(r, "forum_topic", False))
        top_id = getattr(r, "reply_to_top_id", None)
        r_msg_id = getattr(r, "reply_to_msg_id", None)

        if is_forum_reply:
            if topic_id is None:
                topic_id = top_id or r_msg_id or 1
            if top_id is not None and r_msg_id is not None and r_msg_id != top_id:
                reply_msg_id = r_msg_id
        else:
            if r_msg_id is not None:
                reply_msg_id = r_msg_id
            if is_forum and topic_id is None:
                topic_id = 1
    elif is_forum and topic_id is None:
        topic_id = 1

    return topic_id, reply_msg_id


def _extract_reactions(msg: Any) -> dict[str, int]:
    reactions_obj = getattr(msg, "reactions", None)
    results = getattr(reactions_obj, "results", None) if reactions_obj else None
    if not results:
        return {}
    out: dict[str, int] = {}
    for res in results:
        count = getattr(res, "count", 0)
        if not count:
            continue
        react = getattr(res, "reaction", None)
        emoticon = getattr(react, "emoticon", None)
        if emoticon:
            out[str(emoticon)] = int(count)
        else:
            doc_id = getattr(react, "document_id", None)
            if doc_id is not None:
                out[f"custom:{doc_id}"] = int(count)
    return out


def _snippet(text: str, max_len: int = 90) -> str:
    flat = " ".join((text or "").split())
    if len(flat) <= max_len:
        return flat
    return flat[: max_len - 3] + "..."


class TelegramSession:
    """Async context manager wrapping Telethon with cross-process file lock & caches."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock_fh = None
        self.client: TelegramClient | None = None
        self._sender_cache: dict[int, SenderInfo] = {}

    async def __aenter__(self) -> "TelegramSession":
        self.settings.ensure_dirs()
        self._lock_fh = open(self.settings.lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("[tg-fetch] Waiting for another tg-fetch process to release the session lock...", file=sys.stderr)
            await asyncio.to_thread(fcntl.flock, self._lock_fh.fileno(), fcntl.LOCK_EX)

        self.client = TelegramClient(
            str(self.settings.session_path),
            self.settings.api_id,
            self.settings.api_hash,
        )
        await self.client.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        try:
            if self.client is not None:
                await self.client.disconnect()
        finally:
            if self._lock_fh is not None:
                try:
                    fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    self._lock_fh.close()
                    self._lock_fh = None

    def _require_client(self) -> TelegramClient:
        if self.client is None:
            raise RuntimeError("TelegramSession has not been started.")
        return self.client

    async def _resolve_sender(self, msg: Any) -> SenderInfo:
        sid = getattr(msg, "sender_id", None)
        if sid is not None and sid in self._sender_cache:
            return self._sender_cache[sid]

        sender = getattr(msg, "sender", None)
        if sender is None:
            try:
                sender = await msg.get_sender()
            except Exception:
                sender = None

        info = SenderInfo(
            id=getattr(sender, "id", sid),
            name=_entity_display_name(sender),
            username=getattr(sender, "username", None),
            is_bot=bool(getattr(sender, "bot", False)),
        )
        if info.id is not None:
            self._sender_cache[info.id] = info
        return info

    async def sync_dialogs(self, store: Store, include_dms: bool = False) -> list[ChatInfo]:
        client = self._require_client()
        chats: list[ChatInfo] = []

        async for dialog in client.iter_dialogs():
            entity = dialog.entity
            cid = dialog.id
            username = getattr(entity, "username", None)
            is_forum = bool(getattr(entity, "forum", False))
            migrated_to: int | None = None

            if isinstance(entity, types.Channel):
                kind = "channel" if getattr(entity, "broadcast", False) else "supergroup"
            elif isinstance(entity, types.Chat):
                kind = "group"
                mig = getattr(entity, "migrated_to", None)
                mig_cid = getattr(mig, "channel_id", None)
                if mig_cid:
                    migrated_to = int(f"-100{mig_cid}")
            elif isinstance(entity, types.User):
                if not include_dms:
                    continue
                kind = "bot" if getattr(entity, "bot", False) else "dm"
            else:
                continue

            chats.append(
                ChatInfo(
                    chat_id=cid,
                    name=dialog.name or _entity_display_name(entity),
                    kind=kind,
                    username=username,
                    is_forum=is_forum,
                    migrated_to=migrated_to,
                )
            )

        store.upsert_chats(chats)
        return chats

    async def sync_topics(self, store: Store, chat_ref: int | str) -> list[TopicInfo]:
        client = self._require_client()
        entity = await call_with_flood_wait(lambda: client.get_entity(chat_ref))
        chat_id = utils.get_peer_id(entity)

        if not getattr(entity, "forum", False):
            return []

        topics: list[TopicInfo] = []
        seen_ids: set[int] = set()
        offset_date: datetime | None = None
        offset_id = 0
        offset_topic = 0

        while True:
            req = _get_forum_topics_request(entity, offset_date, offset_id, offset_topic, limit=100)
            res = await call_with_flood_wait(lambda r=req: client(r))
            batch = getattr(res, "topics", None) or []
            if not batch:
                break

            added = 0
            for t in batch:
                if not isinstance(t, types.ForumTopic):
                    continue
                if t.id in seen_ids:
                    continue
                seen_ids.add(t.id)
                topics.append(
                    TopicInfo(
                        chat_id=chat_id,
                        topic_id=t.id,
                        title=t.title,
                        closed=bool(getattr(t, "closed", False)),
                        pinned=bool(getattr(t, "pinned", False)),
                    )
                )
                added += 1

            if len(batch) < 100 or added == 0:
                break

            last = batch[-1]
            offset_topic = getattr(last, "id", 0)
            offset_id = getattr(last, "top_message", 0)
            offset_date = getattr(last, "date", None)

        store.upsert_topics(chat_id, topics)
        # Ensure chat is marked as forum in store
        store.upsert_chats(
            [
                ChatInfo(
                    chat_id=chat_id,
                    name=_entity_display_name(entity),
                    kind="supergroup",
                    username=getattr(entity, "username", None),
                    is_forum=True,
                )
            ]
        )
        return topics

    async def fetch_messages(
        self,
        store: Store,
        chat_ref: int | str,
        *,
        topic_id: int | None = None,
        limit: int | None = 100,
        since: datetime | None = None,
        until: datetime | None = None,
        after_id: int | None = None,
        before_id: int | None = None,
        around_id: int | None = None,
        window: int = 15,
        from_user: str | None = None,
        query: str | None = None,
        pinned_only: bool = False,
        has_media: bool = False,
        exclude_bots: bool = False,
        resolve_replies: bool = True,
        download_photos: bool = False,
        download_files: bool = False,
        resize: int | None = None,
        preview_docs: bool = False,
        transcribe: bool = False,
    ) -> list[MessageRecord]:
        client = self._require_client()
        entity = await call_with_flood_wait(lambda: client.get_entity(chat_ref))
        chat_id = utils.get_peer_id(entity)
        chat_name = _entity_display_name(entity)
        chat_username = getattr(entity, "username", None)
        is_forum = bool(getattr(entity, "forum", False))

        # Keep chat metadata fresh
        kind = "dm"
        if isinstance(entity, types.Channel):
            kind = "channel" if getattr(entity, "broadcast", False) else "supergroup"
        elif isinstance(entity, types.Chat):
            kind = "group"
        elif isinstance(entity, types.User) and getattr(entity, "bot", False):
            kind = "bot"
        store.upsert_chats(
            [
                ChatInfo(
                    chat_id=chat_id,
                    name=chat_name,
                    kind=kind,
                    username=chat_username,
                    is_forum=is_forum,
                )
            ]
        )

        # Auto-fetch forum topic names if missing
        topic_map = store.get_topic_map(chat_id)
        if is_forum and not topic_map:
            try:
                topics = await self.sync_topics(store, chat_id)
                topic_map = {t.topic_id: t.title for t in topics}
            except Exception:
                topic_map = {}

        since_utc = since.astimezone(timezone.utc) if since else None
        until_utc = until.astimezone(timezone.utc) if until else None

        # Server-side from_user only if exact @username or numeric user ID
        server_from_user: Any = None
        client_from_filter: str | None = None
        if from_user:
            fu = from_user.strip()
            if fu.startswith("@") or fu.isdigit():
                server_from_user = int(fu) if fu.isdigit() else fu
            else:
                client_from_filter = fu.lower()

        raw_messages: list[Any] = []
        if around_id is not None:
            before_kwargs: dict[str, Any] = {"max_id": around_id + 1, "limit": window + 1}
            after_kwargs: dict[str, Any] = {"min_id": around_id, "limit": window, "reverse": True}
            if topic_id is not None:
                before_kwargs["reply_to"] = topic_id
                after_kwargs["reply_to"] = topic_id
            seen: dict[int, Any] = {}
            async for m in client.iter_messages(entity, **before_kwargs):
                seen[m.id] = m
            async for m in client.iter_messages(entity, **after_kwargs):
                seen[m.id] = m
            raw_messages = [seen[k] for k in sorted(seen.keys())]
        else:
            iter_kwargs: dict[str, Any] = {}
            if limit is not None:
                iter_kwargs["limit"] = limit
            if topic_id is not None:
                iter_kwargs["reply_to"] = topic_id
            if after_id is not None:
                iter_kwargs["min_id"] = after_id
                if until_utc is None and before_id is None:
                    iter_kwargs["reverse"] = True
            if before_id is not None:
                iter_kwargs["max_id"] = before_id
            if query:
                iter_kwargs["search"] = query
            if server_from_user is not None:
                iter_kwargs["from_user"] = server_from_user
            if pinned_only:
                iter_kwargs["filter"] = types.InputMessagesFilterPinned()

            reverse_mode = bool(iter_kwargs.get("reverse", False))
            if until_utc is not None and not reverse_mode:
                iter_kwargs["offset_date"] = until_utc

            collected: list[Any] = []
            async for m in client.iter_messages(entity, **iter_kwargs):
                if m.date is None:
                    continue
                m_utc = m.date.astimezone(timezone.utc) if m.date.tzinfo else m.date.replace(tzinfo=timezone.utc)
                if until_utc is not None and m_utc > until_utc:
                    if reverse_mode:
                        break
                    continue
                if since_utc is not None and m_utc < since_utc:
                    if not reverse_mode:
                        break
                    continue
                collected.append(m)
                if limit is not None and len(collected) >= limit:
                    break

            if not reverse_mode:
                collected.reverse()
            raw_messages = collected

        tz = self.settings.tz
        records: list[MessageRecord] = []
        raw_by_id: dict[int, Any] = {m.id: m for m in raw_messages}
        media_tasks: list[tuple[Any, MediaItem, int, datetime]] = []
        pending_reply_ids: set[int] = set()

        for msg in raw_messages:
            media_item = classify_message_media(msg)
            text = msg.text or ""
            if not text and media_item is None:
                continue
            if has_media and media_item is None:
                continue

            sender = await self._resolve_sender(msg)
            if exclude_bots and sender.is_bot:
                continue
            if client_from_filter:
                haystack = f"{sender.name} {sender.username or ''}".lower()
                if client_from_filter not in haystack:
                    continue

            msg_dt_utc = msg.date.astimezone(timezone.utc) if msg.date.tzinfo else msg.date.replace(tzinfo=timezone.utc)
            msg_dt_local = msg_dt_utc.astimezone(tz)
            tid, reply_id = _extract_topic_and_reply(msg, is_forum=is_forum, forced_topic=topic_id)
            t_name = topic_map.get(tid) if tid is not None else None

            reply_info: ReplyInfo | None = None
            if reply_id is not None:
                reply_info = ReplyInfo(id=reply_id)
                if reply_id not in raw_by_id:
                    pending_reply_ids.add(reply_id)

            fwd_from: str | None = None
            if getattr(msg, "fwd_from", None):
                fwd = msg.fwd_from
                if getattr(fwd, "from_name", None):
                    fwd_from = str(fwd.from_name)
                elif getattr(fwd, "from_id", None):
                    try:
                        f_ent = await client.get_entity(fwd.from_id)
                        fwd_from = _entity_display_name(f_ent)
                    except Exception:
                        fwd_from = str(fwd.from_id)

            media_list: list[MediaItem] = []
            if media_item is not None:
                media_list.append(media_item)
                media_tasks.append((msg, media_item, chat_id, msg_dt_local))

            link = build_message_link(chat_id, msg.id, username=chat_username, topic_id=tid if is_forum else None)

            records.append(
                MessageRecord(
                    id=msg.id,
                    chat_id=chat_id,
                    chat_name=chat_name,
                    topic_id=tid,
                    topic_name=t_name,
                    date_iso=msg_dt_local.isoformat(timespec="seconds"),
                    date_ts=msg_dt_utc.timestamp(),
                    edited=bool(getattr(msg, "edit_date", None)),
                    pinned=bool(getattr(msg, "pinned", False)),
                    sender=sender,
                    reply_to=reply_info,
                    forward_from=fwd_from,
                    reactions=_extract_reactions(msg),
                    text=text,
                    media=media_list,
                    link=link,
                )
            )

        # Populate reply snippets (from batch first, optionally fetching missing targets)
        fetched_replies: dict[int, Any] = dict(raw_by_id)
        if resolve_replies and pending_reply_ids:
            ids_to_fetch = sorted(pending_reply_ids)[:30]
            try:
                extra = await call_with_flood_wait(lambda: client.get_messages(entity, ids=ids_to_fetch))
                if isinstance(extra, list):
                    for em in extra:
                        if em is not None:
                            fetched_replies[em.id] = em
                elif extra is not None:
                    fetched_replies[extra.id] = extra
            except Exception:
                pass

        for rec in records:
            if rec.reply_to and rec.reply_to.id in fetched_replies:
                target_msg = fetched_replies[rec.reply_to.id]
                r_sender = await self._resolve_sender(target_msg)
                rec.reply_to.sender = r_sender.name
                r_text = getattr(target_msg, "text", None) or ""
                if not r_text:
                    rm = classify_message_media(target_msg)
                    r_text = f"[{rm.type}]" if rm else ""
                rec.reply_to.snippet = _snippet(r_text) if r_text else None

        # Concurrent media downloads
        if media_tasks and (download_photos or download_files or transcribe):
            await download_media_batch(
                client=client,
                tasks=media_tasks,
                media_dir=self.settings.media_dir,
                download_photos=download_photos,
                download_files=download_files,
                resize=resize if resize is not None else self.settings.default_resize,
                max_file_mb=self.settings.max_file_mb,
                preview_docs=preview_docs,
                transcribe=transcribe,
                concurrency=self.settings.media_concurrency,
            )

        if records:
            store.upsert_messages(records)

        return records
