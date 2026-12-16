from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from . import __version__
from .client import TelegramSession
from .config import Settings, load_settings
from .formatter import format_digest, format_records
from .media import prune_media
from .resolver import parse_time_spec, resolve_target
from .store import Store
from .sync import format_sync_results, pull_sync_targets


def _open_store(settings: Settings) -> Store:
    return Store(
        settings.db_path,
        memory_json_path=settings.memory_json_path,
        projects_json_path=settings.projects_json_path,
    )


def _write_output(content: str, out_path: str | None) -> None:
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        print(f"Saved output to: {p}", file=sys.stderr)
    else:
        print(content)


def _format_chats(chats, aliases, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(
            {
                "chats": [c.to_dict() for c in chats],
                "aliases": [a.to_dict() for a in aliases],
            },
            ensure_ascii=False,
            indent=2,
        )
    lines = ["Chats & channels:"]
    for c in chats:
        forum_tag = " [forum]" if c.is_forum else ""
        user_tag = f" @{c.username}" if c.username else ""
        lines.append(f"- [{c.kind}{forum_tag}] {c.name}{user_tag} | ID: {c.chat_id}")
    if aliases:
        lines.append("\nSaved aliases:")
        for a in aliases:
            t_str = f" topic={a.topic_id}" if a.topic_id is not None else ""
            note = f" ({a.note})" if a.note else ""
            lines.append(f"- {a.alias} -> chat={a.chat_id}{t_str}{note}")
    return "\n".join(lines)


async def _cmd_chats_sync(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=True)
    with _open_store(settings) as store:
        async with TelegramSession(settings) as tg:
            chats = await tg.sync_dialogs(store, include_dms=args.include_dms)
        active = [c for c in chats if c.migrated_to is None]
        aliases = store.list_aliases()
        print(_format_chats(active, aliases, args.format))
        migrated_count = len(chats) - len(active)
        if args.format != "json":
            print(
                f"\nSynced {len(active)} active chats ({migrated_count} legacy migrated groups hidden) to: {settings.db_path}",
                file=sys.stderr,
            )


def _cmd_chats_list(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=False)
    with _open_store(settings) as store:
        chats = store.list_chats(kind=args.kind, search=args.search, include_migrated=args.include_migrated)
        aliases = store.list_aliases()
        print(_format_chats(chats, aliases, args.format))


async def _cmd_topics(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=False)
    with _open_store(settings) as store:
        resolved = resolve_target(args.target, None, store)
        topics = store.list_topics(resolved.chat_id) if isinstance(resolved.chat_id, int) else []
        if args.refresh or not topics:
            settings = load_settings(require_credentials=True)
            async with TelegramSession(settings) as tg:
                topics = await tg.sync_topics(store, resolved.chat_id)
        if args.format == "json":
            print(json.dumps([t.to_dict() for t in topics], ensure_ascii=False, indent=2))
            return
        if not topics:
            print(f"No forum topics found for '{args.target}' (the group may not have Forum mode enabled).")
            return
        print(f"Forum topics ({len(topics)}):")
        for t in topics:
            flags = []
            if t.pinned:
                flags.append("pinned")
            if t.closed:
                flags.append("closed")
            f_str = f" [{', '.join(flags)}]" if flags else ""
            print(f"- #{t.topic_id}: {t.title}{f_str}")


async def _cmd_fetch(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=not args.local)
    tz_name = args.tz or settings.timezone
    with _open_store(settings) as store:
        resolved = resolve_target(args.target, args.topic, store)
        since_dt = parse_time_spec(args.since, tz_name) if args.since else None
        until_dt = parse_time_spec(args.until, tz_name) if args.until else None

        if args.save and isinstance(resolved.chat_id, int):
            store.set_alias(args.save, resolved.chat_id, resolved.topic_id)

        if args.local:
            if not isinstance(resolved.chat_id, int):
                raise ValueError("--local mode requires a chat already present in the local database.")
            records = store.query_cached_messages(
                resolved.chat_id,
                topic_id=resolved.topic_id,
                since_ts=since_dt.timestamp() if since_dt else None,
                until_ts=until_dt.timestamp() if until_dt else None,
                limit=args.limit,
            )
        else:
            around_id = args.around
            if around_id is None and resolved.msg_id is not None and resolved.topic_id is None:
                # Non-forum message link https://t.me/c/<chat>/<msg_id> -> fetch context around it
                around_id = resolved.msg_id

            async with TelegramSession(settings) as tg:
                records = await tg.fetch_messages(
                    store,
                    resolved.chat_id,
                    topic_id=resolved.topic_id,
                    limit=args.limit,
                    since=since_dt,
                    until=until_dt,
                    after_id=args.after_id,
                    before_id=args.before_id,
                    around_id=around_id,
                    window=args.window,
                    from_user=args.from_user,
                    query=args.query,
                    pinned_only=args.pinned,
                    has_media=args.has_media,
                    exclude_bots=args.exclude_bots,
                    resolve_replies=not args.no_resolve_replies,
                    download_photos=args.media,
                    download_files=args.files,
                    resize=args.resize,
                    preview_docs=args.preview_docs or args.files,
                    transcribe=args.transcribe,
                )
                if args.save and not isinstance(resolved.chat_id, int) and records:
                    store.set_alias(args.save, records[0].chat_id, resolved.topic_id)

        output = format_records(
            records,
            fmt=args.format,
            redact_secrets=args.redact_secrets,
            untrusted_wrap=args.untrusted_wrap,
            group_by=args.group_by,
            source_label=str(resolved.chat_id),
        )
        _write_output(output, args.out)


async def _cmd_search(args: argparse.Namespace) -> None:
    use_remote = args.remote
    settings = load_settings(require_credentials=use_remote)
    tz_name = args.tz or settings.timezone
    with _open_store(settings) as store:
        chat_ref: int | str | None = None
        topic_id: int | None = None
        if args.chat:
            resolved = resolve_target(args.chat, args.topic, store)
            chat_ref = resolved.chat_id
            topic_id = resolved.topic_id

        since_dt = parse_time_spec(args.since, tz_name) if args.since else None
        until_dt = parse_time_spec(args.until, tz_name) if args.until else None

        if use_remote:
            if chat_ref is None:
                raise ValueError("`--chat <target>` is required when using `--remote` search.")
            async with TelegramSession(settings) as tg:
                records = await tg.fetch_messages(
                    store,
                    chat_ref,
                    topic_id=topic_id,
                    query=args.query,
                    from_user=args.from_user,
                    since=since_dt,
                    until=until_dt,
                    limit=args.limit,
                )
        else:
            cid_int = chat_ref if isinstance(chat_ref, int) else None
            records = store.search_fts(
                args.query,
                chat_id=cid_int,
                topic_id=topic_id,
                sender=args.from_user,
                since_ts=since_dt.timestamp() if since_dt else None,
                until_ts=until_dt.timestamp() if until_dt else None,
                limit=args.limit,
            )

        output = format_records(
            records,
            fmt=args.format,
            redact_secrets=args.redact_secrets,
            untrusted_wrap=args.untrusted_wrap,
            source_label=f"search:{args.query}",
        )
        _write_output(output, args.out)


async def _cmd_digest(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=True)
    tz_name = args.tz or settings.timezone
    with _open_store(settings) as store:
        resolved = resolve_target(args.target, args.topic, store)
        since_dt = parse_time_spec(args.since, tz_name)
        until_dt = parse_time_spec(args.until, tz_name) if args.until else None
        async with TelegramSession(settings) as tg:
            records = await tg.fetch_messages(
                store,
                resolved.chat_id,
                topic_id=resolved.topic_id,
                since=since_dt,
                until=until_dt,
                limit=args.limit,
                download_photos=args.media,
                download_files=args.files,
                resize=args.resize,
                preview_docs=args.files,
                transcribe=args.transcribe,
            )
        output = format_digest(
            records,
            group_by=args.group_by,
            redact_secrets=not args.no_redact,
            untrusted_wrap=args.untrusted_wrap,
        )
        _write_output(output, args.out)


async def _cmd_sync(args: argparse.Namespace) -> None:
    if args.sync_cmd == "status":
        settings = load_settings(require_credentials=False)
        with _open_store(settings) as store:
            targets = store.list_sync_targets(profile=args.profile)
            if args.format == "json":
                print(json.dumps([t.to_dict() for t in targets], ensure_ascii=False, indent=2))
                return
            if not targets:
                print("No sync targets configured. Add one with `tg-fetch sync add <name> <chat>`.")
                return
            for t in targets:
                topic_str = f" topic={t.topic_id}" if t.topic_id is not None else ""
                print(
                    f"- [{t.profile}] {t.name}: chat={t.chat_id}{topic_str} | last_id={t.last_id} | notes={t.notes_path or '-'}"
                )
        return

    if args.sync_cmd == "add":
        settings = load_settings(require_credentials=False)
        with _open_store(settings) as store:
            resolved = resolve_target(args.target, args.topic, store)
            if not isinstance(resolved.chat_id, int):
                raise ValueError("A numeric chat_id is required for sync targets (run `tg-fetch chats sync` first).")
            t = store.upsert_sync_target(
                name=args.name,
                chat_id=resolved.chat_id,
                profile=args.profile,
                topic_id=resolved.topic_id,
                notes_path=args.notes or "",
                last_id=args.last_id,
            )
            print(f"Saved sync target '{t.name}' -> chat={t.chat_id} profile={t.profile} last_id={t.last_id}")
        return

    if args.sync_cmd == "remove":
        settings = load_settings(require_credentials=False)
        with _open_store(settings) as store:
            ok = store.remove_sync_target(args.name)
            print(f"Removed sync target '{args.name}'." if ok else f"Sync target '{args.name}' not found.")
        return

    if args.sync_cmd == "commit":
        settings = load_settings(require_credentials=False)
        with _open_store(settings) as store:
            t = store.commit_sync_target(args.name, args.last_id, force=args.force)
            print(f"Committed '{t.name}' -> last_id={t.last_id}")
        return

    if args.sync_cmd == "pull":
        settings = load_settings(require_credentials=True)
        with _open_store(settings) as store:
            results = await pull_sync_targets(
                settings,
                store,
                profile=None if args.all else args.profile,
                project=args.project,
                limit=args.limit,
                download_photos=not args.no_media,
                download_files=args.files,
                resize=args.resize,
                preview_docs=args.files,
                transcribe=args.transcribe,
            )
            output = format_sync_results(
                results,
                fmt=args.format,
                redact_secrets=not args.no_redact,
                untrusted_wrap=args.untrusted_wrap,
                group_by=args.group_by,
            )
            _write_output(output, args.out)


def _cmd_alias(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=False)
    with _open_store(settings) as store:
        if args.alias_cmd == "list":
            aliases = store.list_aliases()
            if args.format == "json":
                print(json.dumps([a.to_dict() for a in aliases], ensure_ascii=False, indent=2))
                return
            if not aliases:
                print("No aliases configured.")
                return
            for a in aliases:
                t_str = f" topic={a.topic_id}" if a.topic_id is not None else ""
                note = f" ({a.note})" if a.note else ""
                print(f"- {a.alias} -> chat={a.chat_id}{t_str}{note}")
        elif args.alias_cmd == "set":
            resolved = resolve_target(args.target, args.topic, store)
            if not isinstance(resolved.chat_id, int):
                raise ValueError("A numeric chat_id is required to save an alias.")
            a = store.set_alias(args.name, resolved.chat_id, resolved.topic_id, note=args.note or "")
            print(f"Saved alias '{a.alias}' -> chat={a.chat_id} topic={a.topic_id}")
        elif args.alias_cmd == "rm":
            ok = store.delete_alias(args.name)
            print(f"Removed alias '{args.name}'." if ok else f"Alias '{args.name}' not found.")


def _cmd_media(args: argparse.Namespace) -> None:
    settings = load_settings(require_credentials=False)
    if args.media_cmd == "prune":
        older_days: float | None = None
        if args.older_than:
            s = args.older_than.strip().lower()
            if s.endswith("d") and s[:-1].replace(".", "", 1).isdigit():
                older_days = float(s[:-1])
            elif s.endswith("h") and s[:-1].replace(".", "", 1).isdigit():
                older_days = float(s[:-1]) / 24.0
            else:
                older_days = float(s)
        rep = prune_media(
            settings.media_dir,
            older_than_days=older_days,
            max_size_mb=args.max_size_mb,
            dry_run=args.dry_run,
        )
        prefix = "[DRY-RUN] " if rep.dry_run else ""
        print(
            f"{prefix}Scanned {rep.scanned_files} files | Deleted {rep.deleted_files} files "
            f"({rep.freed_bytes / (1024 * 1024):.2f} MB) | Remaining {rep.remaining_bytes / (1024 * 1024):.2f} MB"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tg-fetch",
        description="Local-first Telegram Intelligence CLI, Sync Engine & MCP Server for AI Agents",
    )
    parser.add_argument("--version", action="version", version=f"tg-fetch {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # Shorthand `list` (back-compat with v1)
    p_list = sub.add_parser("list", help="Sync and list chats/channels (or pass --local for offline listing)")
    p_list.add_argument("--local", action="store_true", help="Read chats from local SQLite cache offline")
    p_list.add_argument("--include-dms", action="store_true", help="Include direct messages and bots when syncing")
    p_list.add_argument("--kind", choices=["group", "supergroup", "channel", "dm", "bot"])
    p_list.add_argument("--search", help="Filter by name or username")
    p_list.add_argument("--include-migrated", action="store_true", help="Include legacy migrated basic groups")
    p_list.add_argument("--format", "-f", choices=["text", "json"], default="text")

    # `chats`
    p_chats = sub.add_parser("chats", help="Manage cached chats, groups, channels, and DMs")
    sub_chats = p_chats.add_subparsers(dest="chats_cmd", required=True)
    p_csync = sub_chats.add_parser("sync", help="Sync Telegram dialogs into local SQLite store")
    p_csync.add_argument("--include-dms", action="store_true", help="Include direct messages and bots")
    p_csync.add_argument("--format", "-f", choices=["text", "json"], default="text")
    p_clist = sub_chats.add_parser("list", help="List cached chats offline from SQLite")
    p_clist.add_argument("--kind", choices=["group", "supergroup", "channel", "dm", "bot"])
    p_clist.add_argument("--search", help="Filter by name or username")
    p_clist.add_argument("--include-migrated", action="store_true", help="Include legacy migrated basic groups")
    p_clist.add_argument("--format", "-f", choices=["text", "json"], default="text")

    # `topics`
    p_topics = sub.add_parser("topics", help="List forum topics of a Telegram supergroup")
    p_topics.add_argument("target", help="Telegram link, alias, chat name, or numeric ID")
    p_topics.add_argument("--refresh", "-r", action="store_true", help="Fetch fresh topics from Telegram")
    p_topics.add_argument("--format", "-f", choices=["text", "json"], default="text")

    # `fetch`
    p_fetch = sub.add_parser("fetch", help="Fetch messages from a group, channel, topic, or DM")
    p_fetch.add_argument("target", help="t.me link, alias, @username, me, numeric ID, or chat name")
    p_fetch.add_argument("--topic", "-t", help="Topic ID or topic title")
    p_fetch.add_argument("--limit", "-l", type=int, default=100, help="Maximum messages to fetch (default: 100)")
    p_fetch.add_argument("--since", help="Fetch messages since time (e.g. 24h, 7d, today, 2026-12-15)")
    p_fetch.add_argument("--until", help="Fetch messages until time")
    p_fetch.add_argument("--after-id", type=int, help="Fetch messages with id > after_id")
    p_fetch.add_argument("--before-id", type=int, help="Fetch messages with id < before_id")
    p_fetch.add_argument("--around", type=int, help="Fetch surrounding context around a specific message ID")
    p_fetch.add_argument("--window", type=int, default=15, help="Messages before/after --around (default: 15)")
    p_fetch.add_argument("--from", dest="from_user", help="Filter by sender (@username, user ID, or display name)")
    p_fetch.add_argument("--query", "-q", help="Server-side keyword filter")
    p_fetch.add_argument("--pinned", action="store_true", help="Fetch pinned messages only")
    p_fetch.add_argument("--has-media", action="store_true", help="Fetch messages with media attachments only")
    p_fetch.add_argument("--exclude-bots", action="store_true", help="Exclude messages sent by bots")
    p_fetch.add_argument("--no-resolve-replies", action="store_true", help="Skip fetching missing replied-to message snippets")
    p_fetch.add_argument("--media", "-m", action="store_true", help="Download attached photos")
    p_fetch.add_argument("--files", action="store_true", help="Download documents, audio, and video up to max_file_mb")
    p_fetch.add_argument("--resize", type=int, help="Resize downloaded photos to max edge pixels (e.g. 1280)")
    p_fetch.add_argument("--preview-docs", action="store_true", help="Extract text/PDF previews for downloaded documents")
    p_fetch.add_argument("--transcribe", action="store_true", help="Transcribe voice/audio notes (requires [voice] extra)")
    p_fetch.add_argument("--redact-secrets", action="store_true", help="Automatically redact API keys, tokens, passwords, and private keys")
    p_fetch.add_argument("--untrusted-wrap", action="store_true", help="Wrap output in <untrusted_telegram_data> tags")
    p_fetch.add_argument("--group-by", choices=["topic", "day"], help="Group formatted output by topic or day")
    p_fetch.add_argument("--format", "-f", choices=["text", "md", "json", "jsonl"], default="text")
    p_fetch.add_argument("--tz", help="Display timezone (default: TG_TZ env or UTC)")
    p_fetch.add_argument("--local", action="store_true", help="Read messages from local SQLite cache only")
    p_fetch.add_argument("--save", "-s", help="Save this target/topic as a reusable alias")
    p_fetch.add_argument("--out", "-o", help="Write output to file instead of stdout")

    # `search`
    p_search = sub.add_parser("search", help="Search messages (local SQLite FTS5 by default, or --remote)")
    p_search.add_argument("query", help="Search query")
    p_search.add_argument("--chat", "-c", help="Restrict search to a specific chat/alias/ID")
    p_search.add_argument("--topic", "-t", help="Restrict search to a specific topic")
    p_search.add_argument("--from", dest="from_user", help="Filter by sender")
    p_search.add_argument("--since", help="Filter messages on or after time")
    p_search.add_argument("--until", help="Filter messages on or before time")
    p_search.add_argument("--limit", "-l", type=int, default=50)
    p_search.add_argument("--remote", action="store_true", help="Run search remotely on Telegram servers instead of local FTS5")
    p_search.add_argument("--redact-secrets", action="store_true")
    p_search.add_argument("--untrusted-wrap", action="store_true")
    p_search.add_argument("--format", "-f", choices=["text", "md", "json", "jsonl"], default="text")
    p_search.add_argument("--tz", help="Display timezone")
    p_search.add_argument("--out", "-o", help="Write output to file")

    # `digest`
    p_digest = sub.add_parser("digest", help="Generate a topic- or day-grouped digest over a time window")
    p_digest.add_argument("target", help="Link, alias, chat name, or ID")
    p_digest.add_argument("--topic", "-t", help="Restrict to a single topic")
    p_digest.add_argument("--since", default="24h", help="Time window start (default: 24h)")
    p_digest.add_argument("--until", help="Time window end")
    p_digest.add_argument("--limit", "-l", type=int, default=500)
    p_digest.add_argument("--group-by", choices=["topic", "day"], default="topic")
    p_digest.add_argument("--media", "-m", action="store_true")
    p_digest.add_argument("--files", action="store_true")
    p_digest.add_argument("--resize", type=int, default=1280)
    p_digest.add_argument("--transcribe", action="store_true")
    p_digest.add_argument("--no-redact", action="store_true", help="Disable secret redaction (enabled by default)")
    p_digest.add_argument("--untrusted-wrap", action="store_true")
    p_digest.add_argument("--tz", help="Display timezone")
    p_digest.add_argument("--out", "-o", help="Write output to file")

    # `sync`
    p_sync = sub.add_parser("sync", help="Multi-chat incremental sync engine with two-phase commit")
    sub_sync = p_sync.add_subparsers(dest="sync_cmd", required=True)

    p_spull = sub_sync.add_parser("pull", help="Pull new messages after each target's saved cursor (does not commit)")
    p_spull.add_argument("--profile", default="pm", help="Sync profile name (default: pm)")
    p_spull.add_argument("--all", action="store_true", help="Pull targets across all profiles")
    p_spull.add_argument("--project", "-p", help="Pull a single named target")
    p_spull.add_argument("--limit", "-l", type=int, help="Optional per-target message limit")
    p_spull.add_argument("--no-media", action="store_true", help="Skip downloading photos")
    p_spull.add_argument("--files", action="store_true", help="Download documents with text/PDF previews")
    p_spull.add_argument("--resize", type=int, help="Resize downloaded photos (e.g. 1280)")
    p_spull.add_argument("--transcribe", action="store_true")
    p_spull.add_argument("--no-redact", action="store_true", help="Disable secret redaction (enabled by default)")
    p_spull.add_argument("--untrusted-wrap", action="store_true")
    p_spull.add_argument("--group-by", choices=["topic", "day"])
    p_spull.add_argument("--format", "-f", choices=["text", "md", "json"], default="text")
    p_spull.add_argument("--out", "-o")

    p_scommit = sub_sync.add_parser("commit", help="Advance saved cursor after downstream processing succeeds")
    p_scommit.add_argument("name", help="Sync target name")
    p_scommit.add_argument("last_id", type=int, help="Highest processed message ID")
    p_scommit.add_argument("--force", action="store_true", help="Allow moving cursor backwards")

    p_sstatus = sub_sync.add_parser("status", help="Show configured sync targets and their saved cursors")
    p_sstatus.add_argument("--profile", help="Filter by profile")
    p_sstatus.add_argument("--format", "-f", choices=["text", "json"], default="text")

    p_sadd = sub_sync.add_parser("add", help="Add or update a sync target")
    p_sadd.add_argument("name", help="Target name")
    p_sadd.add_argument("target", help="Link, alias, chat name, or numeric ID")
    p_sadd.add_argument("--profile", default="pm")
    p_sadd.add_argument("--topic", "-t")
    p_sadd.add_argument("--notes", default="", help="Optional notes directory path (e.g. Obsidian vault folder)")
    p_sadd.add_argument("--last-id", type=int, default=0)

    p_srm = sub_sync.add_parser("remove", help="Remove a sync target")
    p_srm.add_argument("name")

    # `alias`
    p_alias = sub.add_parser("alias", help="Manage reusable chat/topic aliases")
    sub_alias = p_alias.add_subparsers(dest="alias_cmd", required=True)
    p_alist = sub_alias.add_parser("list", help="List saved aliases")
    p_alist.add_argument("--format", "-f", choices=["text", "json"], default="text")
    p_aset = sub_alias.add_parser("set", help="Create or update an alias")
    p_aset.add_argument("name")
    p_aset.add_argument("target")
    p_aset.add_argument("--topic", "-t")
    p_aset.add_argument("--note", default="")
    p_arm = sub_alias.add_parser("rm", help="Delete an alias")
    p_arm.add_argument("name")

    # `media`
    p_media = sub.add_parser("media", help="Manage downloaded media cache")
    sub_media = p_media.add_subparsers(dest="media_cmd", required=True)
    p_mprune = sub_media.add_parser("prune", help="Remove old or oversized cached media files")
    p_mprune.add_argument("--older-than", help="Delete files older than duration (e.g. 30d, 72h)")
    p_mprune.add_argument("--max-size-mb", type=float, help="Cap total cache size in MB (evicts oldest files first)")
    p_mprune.add_argument("--dry-run", action="store_true", help="Report what would be deleted without modifying files")

    # `mcp`
    sub.add_parser("mcp", help="Run stdio MCP server for AI agents (Antigravity, Claude Code, Codex, Cursor)")

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            if args.local:
                _cmd_chats_list(args)
            else:
                asyncio.run(_cmd_chats_sync(args))
        elif args.command == "chats":
            if args.chats_cmd == "sync":
                asyncio.run(_cmd_chats_sync(args))
            elif args.chats_cmd == "list":
                _cmd_chats_list(args)
        elif args.command == "topics":
            asyncio.run(_cmd_topics(args))
        elif args.command == "fetch":
            asyncio.run(_cmd_fetch(args))
        elif args.command == "search":
            asyncio.run(_cmd_search(args))
        elif args.command == "digest":
            asyncio.run(_cmd_digest(args))
        elif args.command == "sync":
            asyncio.run(_cmd_sync(args))
        elif args.command == "alias":
            _cmd_alias(args)
        elif args.command == "media":
            _cmd_media(args)
        elif args.command == "mcp":
            from .mcp_server import run_mcp_server

            run_mcp_server()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
