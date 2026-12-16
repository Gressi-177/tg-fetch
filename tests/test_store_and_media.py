from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from PIL import Image

from tg_fetch.media import extract_document_preview, prune_media, resize_image_inplace
from tg_fetch.models import MessageRecord, SenderInfo
from tg_fetch.store import Store


def test_store_legacy_migration_fts_and_sync_commit(tmp_path: Path):
    mem_json = tmp_path / "memory.json"
    mem_json.write_text(
        json.dumps(
            {
                "chats": {
                    "-1001234567890": {"name": "acme-eng", "type": "group", "topics": {"General": 1}},
                },
                "aliases": {"acme": {"chat_id": -1001234567890, "topic_id": 1}},
            }
        ),
        encoding="utf-8",
    )
    proj_json = tmp_path / "projects.json"
    proj_json.write_text(
        json.dumps({"Acme": {"chat": -1001234567890, "notes": "/notes/Acme", "last_id": 100}}),
        encoding="utf-8",
    )

    store = Store(tmp_path / "tg.db", memory_json_path=mem_json, projects_json_path=proj_json)
    try:
        assert store.get_chat(-1001234567890) is not None
        assert store.get_alias("acme") is not None
        assert store.get_topic_map(-1001234567890) == {1: "General"}

        t = store.get_sync_target("Acme")
        assert t and t.last_id == 100

        # Prevent cursor from moving backwards without force=True
        with pytest.raises(ValueError):
            store.commit_sync_target("Acme", 50)

        # Forward commit mirrors back to legacy projects.json
        updated = store.commit_sync_target("Acme", 150)
        assert updated.last_id == 150
        mirrored = json.loads(proj_json.read_text(encoding="utf-8"))
        assert mirrored["Acme"]["last_id"] == 150

        # FTS5 Unicode diacritics-insensitive search
        store.upsert_messages(
            [
                MessageRecord(
                    id=151,
                    chat_id=-1001234567890,
                    chat_name="acme-eng",
                    topic_id=1,
                    topic_name="General",
                    date_iso="2026-12-16T15:00:00+00:00",
                    date_ts=1797433200.0,
                    sender=SenderInfo(id=1, name="Alex Kim", username="alex"),
                    text="Deployed café payment gateway to staging successfully.",
                )
            ]
        )
        hits = store.search_fts("cafe payment gateway", chat_id=-1001234567890)
        assert len(hits) == 1 and hits[0].id == 151
    finally:
        store.close()


def test_media_resize_preview_and_prune(tmp_path: Path):
    # Resize oversized image
    img_path = tmp_path / "big.jpg"
    Image.new("RGB", (2400, 1200), color="blue").save(img_path)
    w, h = resize_image_inplace(img_path, max_dim=1200)
    assert (w, h) == (1200, 600)

    # Text preview extraction
    txt_path = tmp_path / "deploy.log"
    txt_path.write_text("line1\nline2\nerror: timeout\n", encoding="utf-8")
    prev = extract_document_preview(txt_path)
    assert prev and "error: timeout" in prev

    # Prune aged media files
    media_root = tmp_path / "media"
    media_root.mkdir()
    old_file = media_root / "old.jpg"
    new_file = media_root / "new.jpg"
    old_file.write_bytes(b"x" * 2048)
    new_file.write_bytes(b"y" * 2048)
    old_ts = time.time() - 40 * 86400
    os.utime(old_file, (old_ts, old_ts))

    dry = prune_media(media_root, older_than_days=30, dry_run=True)
    assert dry.deleted_files == 1 and old_file.exists()

    real = prune_media(media_root, older_than_days=30, dry_run=False)
    assert real.deleted_files == 1 and not old_file.exists() and new_file.exists()
