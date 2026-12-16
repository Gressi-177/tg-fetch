from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .models import (
    AliasInfo,
    ChatInfo,
    MediaItem,
    MessageRecord,
    ReplyInfo,
    SenderInfo,
    SyncTarget,
    TopicInfo,
)

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS chats (
    chat_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    username TEXT,
    is_forum INTEGER NOT NULL DEFAULT 0,
    migrated_to INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topics (
    chat_id INTEGER NOT NULL,
    topic_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    closed INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, topic_id)
);

CREATE TABLE IF NOT EXISTS aliases (
    alias TEXT PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    topic_id INTEGER,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    chat_name TEXT NOT NULL DEFAULT '',
    topic_id INTEGER,
    topic_name TEXT,
    date_iso TEXT NOT NULL,
    date_ts REAL NOT NULL,
    edited INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    sender_id INTEGER,
    sender_name TEXT NOT NULL DEFAULT 'Unknown',
    sender_username TEXT,
    is_bot INTEGER NOT NULL DEFAULT 0,
    reply_to_id INTEGER,
    reply_to_sender TEXT,
    reply_to_snippet TEXT,
    forward_from TEXT,
    reactions_json TEXT NOT NULL DEFAULT '{}',
    text TEXT NOT NULL DEFAULT '',
    media_json TEXT NOT NULL DEFAULT '[]',
    link TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (chat_id, msg_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_date ON messages(chat_id, date_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_chat_topic ON messages(chat_id, topic_id, msg_id DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    chat_id UNINDEXED,
    msg_id UNINDEXED,
    topic_name,
    sender_name,
    text,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS sync_targets (
    name TEXT PRIMARY KEY,
    profile TEXT NOT NULL DEFAULT 'pm',
    chat_id INTEGER NOT NULL,
    topic_id INTEGER,
    notes_path TEXT NOT NULL DEFAULT '',
    last_id INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(
        self,
        db_path: Path,
        memory_json_path: Path | None = None,
        projects_json_path: Path | None = None,
    ) -> None:
        self.db_path = db_path
        self.memory_json_path = memory_json_path
        self.projects_json_path = projects_json_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        self._auto_migrate_legacy()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def _auto_migrate_legacy(self) -> None:
        now = _now_iso()
        # Import memory.json if chats table is empty
        if self.memory_json_path and self.memory_json_path.exists():
            count = self.conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
            alias_count = self.conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
            if count == 0 and alias_count == 0:
                try:
                    data = json.loads(self.memory_json_path.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
                with self.conn:
                    for cid_str, info in data.get("chats", {}).items():
                        try:
                            cid = int(cid_str)
                        except ValueError:
                            continue
                        kind = info.get("type", "group")
                        if kind == "group" and cid_str.startswith("-100"):
                            kind = "supergroup"
                        self.conn.execute(
                            """
                            INSERT OR IGNORE INTO chats (chat_id, name, kind, username, is_forum, migrated_to, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                cid,
                                info.get("name", str(cid)),
                                kind,
                                info.get("username"),
                                int(bool(info.get("is_forum", False))),
                                info.get("migrated_to"),
                                now,
                            ),
                        )
                        for t_name, t_id in (info.get("topics") or {}).items():
                            try:
                                tid = int(t_id)
                            except (TypeError, ValueError):
                                continue
                            self.conn.execute(
                                """
                                INSERT OR IGNORE INTO topics (chat_id, topic_id, title, closed, pinned, updated_at)
                                VALUES (?, ?, ?, 0, 0, ?)
                                """,
                                (cid, tid, str(t_name), now),
                            )
                    for alias, entry in data.get("aliases", {}).items():
                        try:
                            cid = int(entry["chat_id"])
                        except (KeyError, TypeError, ValueError):
                            continue
                        tid = entry.get("topic_id")
                        self.conn.execute(
                            """
                            INSERT OR IGNORE INTO aliases (alias, chat_id, topic_id, note, updated_at)
                            VALUES (?, ?, ?, '', ?)
                            """,
                            (alias, cid, int(tid) if tid is not None else None, now),
                        )

        # Import projects.json if sync_targets table is empty
        if self.projects_json_path and self.projects_json_path.exists():
            t_count = self.conn.execute("SELECT COUNT(*) FROM sync_targets").fetchone()[0]
            if t_count == 0:
                try:
                    projects = json.loads(self.projects_json_path.read_text(encoding="utf-8"))
                except Exception:
                    projects = {}
                with self.conn:
                    for name, p in projects.items():
                        self.conn.execute(
                            """
                            INSERT OR IGNORE INTO sync_targets
                                (name, profile, chat_id, topic_id, notes_path, last_id, updated_at)
                            VALUES (?, 'pm', ?, ?, ?, ?, ?)
                            """,
                            (
                                name,
                                int(p["chat"]),
                                p.get("topic_id"),
                                p.get("notes", ""),
                                int(p.get("last_id", 0)),
                                now,
                            ),
                        )

    # --- Chats ---
    def upsert_chats(self, chats: Iterable[ChatInfo]) -> None:
        now = _now_iso()
        with self.conn:
            for c in chats:
                self.conn.execute(
                    """
                    INSERT INTO chats (chat_id, name, kind, username, is_forum, migrated_to, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        name=excluded.name,
                        kind=excluded.kind,
                        username=excluded.username,
                        is_forum=excluded.is_forum,
                        migrated_to=COALESCE(excluded.migrated_to, chats.migrated_to),
                        updated_at=excluded.updated_at
                    """,
                    (
                        c.chat_id,
                        c.name,
                        c.kind,
                        c.username,
                        int(c.is_forum),
                        c.migrated_to,
                        c.updated_at or now,
                    ),
                )

    def get_chat(self, chat_id: int) -> ChatInfo | None:
        row = self.conn.execute("SELECT * FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return self._row_to_chat(row) if row else None

    def get_chat_by_username(self, username: str) -> ChatInfo | None:
        clean = username.lstrip("@").lower()
        row = self.conn.execute(
            "SELECT * FROM chats WHERE LOWER(username) = ?", (clean,)
        ).fetchone()
        return self._row_to_chat(row) if row else None

    def list_chats(
        self,
        kind: str | None = None,
        search: str | None = None,
        include_migrated: bool = False,
    ) -> list[ChatInfo]:
        clauses: list[str] = []
        params: list[object] = []
        if not include_migrated:
            clauses.append("migrated_to IS NULL")
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if search:
            clauses.append("(LOWER(name) LIKE ? OR LOWER(COALESCE(username, '')) LIKE ?)")
            like = f"%{search.lower()}%"
            params.extend([like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM chats {where} ORDER BY is_forum DESC, name COLLATE NOCASE ASC",
            params,
        ).fetchall()
        return [self._row_to_chat(r) for r in rows]

    @staticmethod
    def _row_to_chat(row: sqlite3.Row) -> ChatInfo:
        return ChatInfo(
            chat_id=row["chat_id"],
            name=row["name"],
            kind=row["kind"],
            username=row["username"],
            is_forum=bool(row["is_forum"]),
            migrated_to=row["migrated_to"],
            updated_at=row["updated_at"],
        )

    # --- Topics ---
    def upsert_topics(self, chat_id: int, topics: Iterable[TopicInfo]) -> None:
        now = _now_iso()
        with self.conn:
            for t in topics:
                self.conn.execute(
                    """
                    INSERT INTO topics (chat_id, topic_id, title, closed, pinned, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id, topic_id) DO UPDATE SET
                        title=excluded.title,
                        closed=excluded.closed,
                        pinned=excluded.pinned,
                        updated_at=excluded.updated_at
                    """,
                    (
                        chat_id,
                        t.topic_id,
                        t.title,
                        int(t.closed),
                        int(t.pinned),
                        t.updated_at or now,
                    ),
                )

    def list_topics(self, chat_id: int) -> list[TopicInfo]:
        rows = self.conn.execute(
            "SELECT * FROM topics WHERE chat_id = ? ORDER BY pinned DESC, topic_id ASC",
            (chat_id,),
        ).fetchall()
        return [
            TopicInfo(
                chat_id=r["chat_id"],
                topic_id=r["topic_id"],
                title=r["title"],
                closed=bool(r["closed"]),
                pinned=bool(r["pinned"]),
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def get_topic_map(self, chat_id: int) -> dict[int, str]:
        return {t.topic_id: t.title for t in self.list_topics(chat_id)}

    # --- Aliases ---
    def set_alias(self, alias: str, chat_id: int, topic_id: int | None = None, note: str = "") -> AliasInfo:
        now = _now_iso()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO aliases (alias, chat_id, topic_id, note, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(alias) DO UPDATE SET
                    chat_id=excluded.chat_id,
                    topic_id=excluded.topic_id,
                    note=excluded.note,
                    updated_at=excluded.updated_at
                """,
                (alias, chat_id, topic_id, note, now),
            )
        return AliasInfo(alias=alias, chat_id=chat_id, topic_id=topic_id, note=note, updated_at=now)

    def delete_alias(self, alias: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM aliases WHERE alias = ?", (alias,))
        return cur.rowcount > 0

    def get_alias(self, alias: str) -> AliasInfo | None:
        row = self.conn.execute("SELECT * FROM aliases WHERE alias = ?", (alias,)).fetchone()
        if not row:
            return None
        return AliasInfo(
            alias=row["alias"],
            chat_id=row["chat_id"],
            topic_id=row["topic_id"],
            note=row["note"],
            updated_at=row["updated_at"],
        )

    def list_aliases(self) -> list[AliasInfo]:
        rows = self.conn.execute("SELECT * FROM aliases ORDER BY alias COLLATE NOCASE ASC").fetchall()
        return [
            AliasInfo(
                alias=r["alias"],
                chat_id=r["chat_id"],
                topic_id=r["topic_id"],
                note=r["note"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    # --- Messages & FTS5 ---
    def upsert_messages(self, records: Iterable[MessageRecord]) -> int:
        count = 0
        with self.conn:
            for r in records:
                self.conn.execute(
                    """
                    INSERT INTO messages (
                        chat_id, msg_id, chat_name, topic_id, topic_name,
                        date_iso, date_ts, edited, pinned,
                        sender_id, sender_name, sender_username, is_bot,
                        reply_to_id, reply_to_sender, reply_to_snippet,
                        forward_from, reactions_json, text, media_json, link
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_id, msg_id) DO UPDATE SET
                        chat_name=excluded.chat_name,
                        topic_id=excluded.topic_id,
                        topic_name=COALESCE(excluded.topic_name, messages.topic_name),
                        date_iso=excluded.date_iso,
                        date_ts=excluded.date_ts,
                        edited=excluded.edited,
                        pinned=excluded.pinned,
                        sender_id=excluded.sender_id,
                        sender_name=excluded.sender_name,
                        sender_username=excluded.sender_username,
                        is_bot=excluded.is_bot,
                        reply_to_id=excluded.reply_to_id,
                        reply_to_sender=COALESCE(excluded.reply_to_sender, messages.reply_to_sender),
                        reply_to_snippet=COALESCE(excluded.reply_to_snippet, messages.reply_to_snippet),
                        forward_from=excluded.forward_from,
                        reactions_json=excluded.reactions_json,
                        text=excluded.text,
                        media_json=excluded.media_json,
                        link=excluded.link
                    """,
                    (
                        r.chat_id,
                        r.id,
                        r.chat_name,
                        r.topic_id,
                        r.topic_name,
                        r.date_iso,
                        r.date_ts,
                        int(r.edited),
                        int(r.pinned),
                        r.sender.id,
                        r.sender.name,
                        r.sender.username,
                        int(r.sender.is_bot),
                        r.reply_to.id if r.reply_to else None,
                        r.reply_to.sender if r.reply_to else None,
                        r.reply_to.snippet if r.reply_to else None,
                        r.forward_from,
                        json.dumps(r.reactions, ensure_ascii=False),
                        r.text,
                        json.dumps([m.to_dict() for m in r.media], ensure_ascii=False),
                        r.link,
                    ),
                )
                # Keep FTS5 synchronized
                self.conn.execute(
                    "DELETE FROM messages_fts WHERE chat_id = ? AND msg_id = ?",
                    (r.chat_id, r.id),
                )
                self.conn.execute(
                    """
                    INSERT INTO messages_fts (chat_id, msg_id, topic_name, sender_name, text)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        r.chat_id,
                        r.id,
                        r.topic_name or "",
                        r.sender.display(),
                        r.text,
                    ),
                )
                count += 1
        return count

    def search_fts(
        self,
        query: str,
        chat_id: int | None = None,
        topic_id: int | None = None,
        sender: str | None = None,
        since_ts: float | None = None,
        until_ts: float | None = None,
        limit: int = 50,
    ) -> list[MessageRecord]:
        # Escape FTS special tokens unless user explicitly uses quotes/operators
        fts_query = _sanitize_fts_query(query)
        clauses = ["messages_fts MATCH ?"]
        params: list[object] = [fts_query]
        if chat_id is not None:
            clauses.append("m.chat_id = ?")
            params.append(chat_id)
        if topic_id is not None:
            clauses.append("m.topic_id = ?")
            params.append(topic_id)
        if sender:
            clauses.append("(LOWER(m.sender_name) LIKE ? OR LOWER(COALESCE(m.sender_username, '')) LIKE ?)")
            like = f"%{sender.lower()}%"
            params.extend([like, like])
        if since_ts is not None:
            clauses.append("m.date_ts >= ?")
            params.append(since_ts)
        if until_ts is not None:
            clauses.append("m.date_ts <= ?")
            params.append(until_ts)
        params.append(limit)

        rows = self.conn.execute(
            f"""
            SELECT m.*
            FROM messages_fts
            JOIN messages m
              ON m.chat_id = messages_fts.chat_id
             AND m.msg_id = messages_fts.msg_id
            WHERE {' AND '.join(clauses)}
            ORDER BY m.date_ts DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        records = [self._row_to_message(r) for r in rows]
        records.reverse()
        return records

    def query_cached_messages(
        self,
        chat_id: int,
        topic_id: int | None = None,
        since_ts: float | None = None,
        until_ts: float | None = None,
        limit: int = 100,
    ) -> list[MessageRecord]:
        clauses = ["chat_id = ?"]
        params: list[object] = [chat_id]
        if topic_id is not None:
            clauses.append("topic_id = ?")
            params.append(topic_id)
        if since_ts is not None:
            clauses.append("date_ts >= ?")
            params.append(since_ts)
        if until_ts is not None:
            clauses.append("date_ts <= ?")
            params.append(until_ts)
        params.append(limit)
        rows = self.conn.execute(
            f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY msg_id DESC LIMIT ?",
            params,
        ).fetchall()
        records = [self._row_to_message(r) for r in rows]
        records.reverse()
        return records

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> MessageRecord:
        media_raw = json.loads(row["media_json"] or "[]")
        media = [MediaItem(**m) for m in media_raw]
        reply = None
        if row["reply_to_id"] is not None:
            reply = ReplyInfo(
                id=row["reply_to_id"],
                sender=row["reply_to_sender"],
                snippet=row["reply_to_snippet"],
            )
        return MessageRecord(
            id=row["msg_id"],
            chat_id=row["chat_id"],
            chat_name=row["chat_name"],
            topic_id=row["topic_id"],
            topic_name=row["topic_name"],
            date_iso=row["date_iso"],
            date_ts=row["date_ts"],
            edited=bool(row["edited"]),
            pinned=bool(row["pinned"]),
            sender=SenderInfo(
                id=row["sender_id"],
                name=row["sender_name"],
                username=row["sender_username"],
                is_bot=bool(row["is_bot"]),
            ),
            reply_to=reply,
            forward_from=row["forward_from"],
            reactions=json.loads(row["reactions_json"] or "{}"),
            text=row["text"],
            media=media,
            link=row["link"],
        )

    # --- Sync Targets ---
    def upsert_sync_target(
        self,
        name: str,
        chat_id: int,
        profile: str = "pm",
        topic_id: int | None = None,
        notes_path: str = "",
        last_id: int = 0,
    ) -> SyncTarget:
        now = _now_iso()
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO sync_targets (name, profile, chat_id, topic_id, notes_path, last_id, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    profile=excluded.profile,
                    chat_id=excluded.chat_id,
                    topic_id=excluded.topic_id,
                    notes_path=excluded.notes_path,
                    last_id=excluded.last_id,
                    updated_at=excluded.updated_at
                """,
                (name, profile, chat_id, topic_id, notes_path, last_id, now),
            )
        target = SyncTarget(
            name=name,
            profile=profile,
            chat_id=chat_id,
            topic_id=topic_id,
            notes_path=notes_path,
            last_id=last_id,
            updated_at=now,
        )
        self._mirror_projects_json()
        return target

    def remove_sync_target(self, name: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM sync_targets WHERE name = ?", (name,))
        if cur.rowcount > 0:
            self._mirror_projects_json()
            return True
        return False

    def get_sync_target(self, name: str) -> SyncTarget | None:
        row = self.conn.execute("SELECT * FROM sync_targets WHERE name = ?", (name,)).fetchone()
        return self._row_to_sync_target(row) if row else None

    def list_sync_targets(self, profile: str | None = None) -> list[SyncTarget]:
        if profile:
            rows = self.conn.execute(
                "SELECT * FROM sync_targets WHERE profile = ? ORDER BY name COLLATE NOCASE ASC",
                (profile,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM sync_targets ORDER BY profile ASC, name COLLATE NOCASE ASC"
            ).fetchall()
        return [self._row_to_sync_target(r) for r in rows]

    def commit_sync_target(self, name: str, new_last_id: int, force: bool = False) -> SyncTarget:
        target = self.get_sync_target(name)
        if target is None:
            raise KeyError(f"Sync target '{name}' not found.")
        if not force and new_last_id < target.last_id:
            raise ValueError(
                f"New last_id ({new_last_id}) is lower than current last_id ({target.last_id}) for '{name}'. Use --force to override."
            )
        now = _now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE sync_targets SET last_id = ?, updated_at = ? WHERE name = ?",
                (new_last_id, now, name),
            )
        target.last_id = new_last_id
        target.updated_at = now
        self._mirror_projects_json()
        return target

    def _mirror_projects_json(self) -> None:
        """Keep legacy projects.json synchronized if it exists."""
        if not self.projects_json_path or not self.projects_json_path.exists():
            return
        pm_targets = self.list_sync_targets(profile="pm")
        payload = {}
        for t in pm_targets:
            entry: dict[str, object] = {
                "chat": t.chat_id,
                "notes": t.notes_path,
                "last_id": t.last_id,
            }
            if t.topic_id is not None:
                entry["topic_id"] = t.topic_id
            payload[t.name] = entry
        self.projects_json_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    @staticmethod
    def _row_to_sync_target(row: sqlite3.Row) -> SyncTarget:
        return SyncTarget(
            name=row["name"],
            profile=row["profile"],
            chat_id=row["chat_id"],
            topic_id=row["topic_id"],
            notes_path=row["notes_path"],
            last_id=row["last_id"],
            updated_at=row["updated_at"],
        )


def _sanitize_fts_query(raw: str) -> str:
    q = raw.strip()
    if not q:
        raise ValueError("Search query must not be empty.")
    # If caller uses explicit quotes or FTS boolean operators, pass through
    if '"' in q or any(op in q.split() for op in ("AND", "OR", "NOT")):
        return q
    # Quote each whitespace token to prevent syntax errors on punctuation (-, :, /, .)
    tokens = [tok.replace('"', '""') for tok in q.split() if tok]
    return " ".join(f'"{t}"' for t in tokens)
