from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import MediaItem

TEXT_PREVIEW_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".json",
    ".jsonl",
    ".yaml",
    ".yml",
    ".toml",
    ".csv",
    ".tsv",
    ".log",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".sql",
    ".sh",
    ".xml",
    ".html",
    ".css",
    ".ini",
    ".cfg",
}


def sanitize_filename(name: str) -> str:
    clean = re.sub(r"[^\w.\-]+", "_", name.strip())
    return clean.strip("._") or "file"


def resize_image_inplace(path: Path, max_dim: int) -> tuple[int | None, int | None]:
    """Resize image if its largest dimension exceeds max_dim. Returns (width, height)."""
    try:
        from PIL import Image
    except ImportError:
        return None, None

    with Image.open(path) as img:
        w, h = img.size
        if max(w, h) <= max_dim:
            return w, h
        scale = max_dim / float(max(w, h))
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        resized = img.resize(new_size, Image.Resampling.LANCZOS)
        if resized.mode not in ("RGB", "L"):
            resized = resized.convert("RGB")
        tmp = path.with_suffix(".tmp.jpg")
        resized.save(tmp, format="JPEG", quality=85, optimize=True)
        os.replace(tmp, path)
        return new_size


def extract_document_preview(path: Path, max_chars: int = 1800) -> str | None:
    ext = path.suffix.lower()
    if ext in TEXT_PREVIEW_EXTS:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None
        lines = raw.splitlines()[:45]
        snippet = "\n".join(lines).strip()
        if len(snippet) > max_chars:
            snippet = snippet[:max_chars] + "\n...[truncated]"
        return snippet or None

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            return None
        try:
            reader = PdfReader(str(path))
            chunks: list[str] = []
            for page in reader.pages[:3]:
                txt = (page.extract_text() or "").strip()
                if txt:
                    chunks.append(txt)
            snippet = "\n---\n".join(chunks).strip()
            if len(snippet) > max_chars:
                snippet = snippet[:max_chars] + "\n...[truncated]"
            return snippet or None
        except Exception:
            return None

    return None


def transcribe_audio_file(path: Path) -> str:
    """Optional voice/audio transcription using mlx-whisper, faster-whisper, or whisper CLI."""
    # 1. mlx-whisper (Apple Silicon native)
    try:
        import mlx_whisper  # type: ignore

        result = mlx_whisper.transcribe(str(path), path_or_hf_repo="mlx-community/whisper-small-mlx")
        text = (result.get("text") or "").strip()
        return text or "[empty audio]"
    except ImportError:
        pass
    except Exception as exc:
        return f"[TRANSCRIPT_ERROR: mlx-whisper failed: {exc}]"

    # 2. faster-whisper
    try:
        from faster_whisper import WhisperModel  # type: ignore

        model = WhisperModel("small", compute_type="int8")
        segments, _ = model.transcribe(str(path))
        text = " ".join(s.text.strip() for s in segments).strip()
        return text or "[empty audio]"
    except ImportError:
        pass
    except Exception as exc:
        return f"[TRANSCRIPT_ERROR: faster-whisper failed: {exc}]"

    # 3. whisper CLI if installed
    whisper_bin = shutil.which("whisper")
    if whisper_bin:
        try:
            out_dir = path.parent / ".transcripts"
            out_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [whisper_bin, str(path), "--model", "small", "--output_format", "txt", "--output_dir", str(out_dir)],
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            txt_file = out_dir / f"{path.stem}.txt"
            if txt_file.exists():
                return txt_file.read_text(encoding="utf-8", errors="replace").strip()
        except Exception as exc:
            return f"[TRANSCRIPT_ERROR: whisper cli failed: {exc}]"

    return "[TRANSCRIPT_UNAVAILABLE: install optional voice extra via `pip install -e '.[voice]'`]"


def classify_message_media(msg: Any) -> MediaItem | None:
    """Inspect a Telethon Message without downloading to classify its media metadata."""
    if getattr(msg, "photo", None):
        return MediaItem(type="photo", mime_type="image/jpeg")

    doc = getattr(msg, "document", None)
    if not doc:
        return None

    file_obj = getattr(msg, "file", None)
    filename = getattr(file_obj, "name", None) if file_obj else None
    mime = getattr(file_obj, "mime_type", None) or getattr(doc, "mime_type", None)
    size = getattr(file_obj, "size", None) or getattr(doc, "size", None)
    duration = getattr(file_obj, "duration", None) if file_obj else None

    if getattr(msg, "sticker", None):
        return MediaItem(type="sticker", filename=filename, mime_type=mime, size_bytes=size)
    if getattr(msg, "voice", None):
        return MediaItem(type="voice", filename=filename or "voice.ogg", mime_type=mime or "audio/ogg", size_bytes=size, duration_sec=duration)
    if getattr(msg, "video_note", None):
        return MediaItem(type="video_note", filename=filename or "video_note.mp4", mime_type=mime or "video/mp4", size_bytes=size, duration_sec=duration)
    if getattr(msg, "video", None):
        return MediaItem(type="video", filename=filename or "video.mp4", mime_type=mime or "video/mp4", size_bytes=size, duration_sec=duration)
    if getattr(msg, "audio", None):
        return MediaItem(type="audio", filename=filename or "audio.mp3", mime_type=mime or "audio/mpeg", size_bytes=size, duration_sec=duration)

    return MediaItem(type="document", filename=filename, mime_type=mime, size_bytes=size)


def _target_media_path(media_dir: Path, chat_id: int, msg_id: int, msg_date: datetime, item: MediaItem) -> Path:
    month_bucket = msg_date.strftime("%Y-%m")
    subdir = media_dir / str(chat_id) / month_bucket
    if item.type == "photo":
        # Reuse existing legacy flat file if already downloaded to avoid duplicate downloads
        legacy = media_dir / f"{chat_id}_{msg_id}.jpg"
        if legacy.exists():
            return legacy
        return subdir / f"{msg_id}.jpg"

    ext = ""
    if item.filename and "." in item.filename:
        ext = Path(item.filename).suffix.lower()
    if not ext:
        ext = {
            "voice": ".ogg",
            "video": ".mp4",
            "video_note": ".mp4",
            "audio": ".mp3",
            "sticker": ".webp",
        }.get(item.type, ".bin")
    safe_base = sanitize_filename(Path(item.filename).stem) if item.filename else item.type
    return subdir / f"{msg_id}_{safe_base}{ext}"


async def download_media_batch(
    client: Any,
    tasks: list[tuple[Any, MediaItem, int, datetime]],
    media_dir: Path,
    download_photos: bool = False,
    download_files: bool = False,
    resize: int | None = None,
    max_file_mb: float = 15.0,
    preview_docs: bool = False,
    transcribe: bool = False,
    concurrency: int = 4,
) -> None:
    """Download eligible media concurrently with bounded semaphore."""
    sem = asyncio.Semaphore(max(1, concurrency))
    max_bytes = int(max_file_mb * 1024 * 1024)

    async def _worker(msg: Any, item: MediaItem, chat_id: int, msg_dt: datetime) -> None:
        should_download = False
        if item.type == "photo" and (download_photos or download_files):
            should_download = True
        elif item.type in {"voice", "audio"} and (transcribe or download_files):
            should_download = True
        elif item.type in {"document", "video", "video_note"} and download_files:
            should_download = True

        if not should_download:
            return

        if item.size_bytes and item.size_bytes > max_bytes and item.type != "photo":
            mb = item.size_bytes / (1024 * 1024)
            item.skipped_reason = f"file too large ({mb:.1f}MB > {max_file_mb:.1f}MB limit)"
            return

        target_path = _target_media_path(media_dir, chat_id, msg.id, msg_dt, item)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        async with sem:
            if not target_path.exists():
                await client.download_media(msg, file=str(target_path))

        if not target_path.exists():
            return

        item.path = str(target_path)
        item.size_bytes = target_path.stat().st_size

        if item.type == "photo" and resize:
            w, h = await asyncio.to_thread(resize_image_inplace, target_path, resize)
            item.width = w
            item.height = h
            item.size_bytes = target_path.stat().st_size
        elif item.type == "photo":
            try:
                from PIL import Image

                with Image.open(target_path) as im:
                    item.width, item.height = im.size
            except Exception:
                pass

        if item.type == "document" and preview_docs:
            item.preview = await asyncio.to_thread(extract_document_preview, target_path)

        if item.type in {"voice", "audio"} and transcribe:
            item.transcript = await asyncio.to_thread(transcribe_audio_file, target_path)

    await asyncio.gather(*(_worker(m, item, cid, dt) for m, item, cid, dt in tasks))


@dataclass
class PruneReport:
    scanned_files: int
    deleted_files: int
    freed_bytes: int
    remaining_bytes: int
    dry_run: bool


def prune_media(
    media_dir: Path,
    older_than_days: float | None = None,
    max_size_mb: float | None = None,
    dry_run: bool = False,
) -> PruneReport:
    if not media_dir.exists():
        return PruneReport(0, 0, 0, 0, dry_run)

    files: list[tuple[Path, float, int]] = []
    for p in media_dir.rglob("*"):
        if p.is_file():
            st = p.stat()
            files.append((p, st.st_mtime, st.st_size))

    # Sort oldest first
    files.sort(key=lambda x: x[1])
    total_bytes = sum(sz for _, _, sz in files)
    now_ts = time.time()
    cutoff_ts = now_ts - older_than_days * 86400.0 if older_than_days is not None else None
    max_bytes = int(max_size_mb * 1024 * 1024) if max_size_mb is not None else None

    to_delete: set[Path] = set()
    freed = 0

    # Pass 1: age cutoff
    if cutoff_ts is not None:
        for p, mtime, sz in files:
            if mtime < cutoff_ts:
                to_delete.add(p)
                freed += sz

    # Pass 2: max size cap (delete oldest remaining files)
    remaining = total_bytes - freed
    if max_bytes is not None and remaining > max_bytes:
        for p, _, sz in files:
            if p in to_delete:
                continue
            to_delete.add(p)
            freed += sz
            remaining -= sz
            if remaining <= max_bytes:
                break

    if not dry_run:
        for p in to_delete:
            try:
                p.unlink()
            except OSError:
                pass
        # Clean empty subdirectories
        for d in sorted((x for x in media_dir.rglob("*") if x.is_dir()), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass

    return PruneReport(
        scanned_files=len(files),
        deleted_files=len(to_delete),
        freed_bytes=freed,
        remaining_bytes=max(0, total_bytes - freed),
        dry_run=dry_run,
    )
