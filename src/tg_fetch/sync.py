from __future__ import annotations

import json
from dataclasses import dataclass

from .client import TelegramSession
from .config import Settings
from .formatter import apply_redaction, format_records, wrap_untrusted
from .models import MessageRecord, SyncTarget
from .store import Store


@dataclass
class SyncPullResult:
    target: SyncTarget
    records: list[MessageRecord]
    max_id: int


async def pull_sync_targets(
    settings: Settings,
    store: Store,
    *,
    profile: str | None = None,
    project: str | None = None,
    limit: int | None = None,
    download_photos: bool = True,
    download_files: bool = False,
    resize: int | None = None,
    preview_docs: bool = False,
    transcribe: bool = False,
    resolve_replies: bool = True,
) -> list[SyncPullResult]:
    if project:
        t = store.get_sync_target(project)
        if t is None:
            raise KeyError(f"Sync target '{project}' not found.")
        targets = [t]
    else:
        targets = store.list_sync_targets(profile=profile)

    if not targets:
        return []

    results: list[SyncPullResult] = []
    async with TelegramSession(settings) as tg:
        for target in targets:
            records = await tg.fetch_messages(
                store,
                target.chat_id,
                topic_id=target.topic_id,
                after_id=target.last_id,
                limit=limit,
                resolve_replies=resolve_replies,
                download_photos=download_photos,
                download_files=download_files,
                resize=resize,
                preview_docs=preview_docs,
                transcribe=transcribe,
            )
            max_id = max((r.id for r in records), default=target.last_id)
            results.append(SyncPullResult(target=target, records=records, max_id=max_id))
    return results


def format_sync_results(
    results: list[SyncPullResult],
    *,
    fmt: str = "text",
    redact_secrets: bool = True,
    untrusted_wrap: bool = False,
    group_by: str | None = None,
) -> str:
    if fmt == "json":
        payload = []
        for res in results:
            recs = apply_redaction(res.records) if redact_secrets else res.records
            payload.append(
                {
                    "name": res.target.name,
                    "profile": res.target.profile,
                    "chat_id": res.target.chat_id,
                    "topic_id": res.target.topic_id,
                    "notes": res.target.notes_path,
                    "last_id": res.target.last_id,
                    "max_id": res.max_id,
                    "new_count": len(recs),
                    "messages": [r.to_dict() for r in recs],
                }
            )
        raw = json.dumps(payload, ensure_ascii=False, indent=2)
        return wrap_untrusted(raw, "sync-pull") if untrusted_wrap else raw

    sections: list[str] = []
    for res in results:
        t = res.target
        header = f"=== {t.name} | profile: {t.profile} | notes: {t.notes_path or '(none)'}"
        sections.append(header)
        if res.records:
            body = format_records(
                res.records,
                fmt="md" if fmt == "md" else "text",
                redact_secrets=redact_secrets,
                untrusted_wrap=False,
                group_by=group_by,
            )
            sections.append(body)
        sections.append(
            f"--- {len(res.records)} new messages after id {t.last_id} in {t.name} (max_id={res.max_id})"
        )

    out = "\n".join(sections) if sections else "(No sync targets configured.)"
    return wrap_untrusted(out, "sync-pull") if untrusted_wrap else out
