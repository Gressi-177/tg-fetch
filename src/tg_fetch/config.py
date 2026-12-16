from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


def _default_base_dir() -> Path:
    env_home = os.environ.get("TG_FETCH_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    # src/tg_fetch/config.py -> repo root
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "pyproject.toml").exists() or (candidate / "my_personal_acc.session").exists():
        return candidate
    return Path.cwd().resolve()


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    api_id: int
    api_hash: str
    session_path: Path
    db_path: Path
    media_dir: Path
    lock_path: Path
    memory_json_path: Path
    projects_json_path: Path
    timezone: str = "UTC"
    default_resize: int | None = None
    max_file_mb: float = 15.0
    media_concurrency: int = 4

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def ensure_dirs(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)


def load_settings(base_dir: Path | None = None, require_credentials: bool = True) -> Settings:
    root = (base_dir or _default_base_dir()).resolve()

    # Load .env files without overwriting explicit environment variables.
    for env_file in (root / ".env", Path.home() / ".config" / "tg-fetch" / ".env"):
        if env_file.exists():
            load_dotenv(env_file, override=False)

    raw_api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()

    if require_credentials and (not raw_api_id or not api_hash):
        raise RuntimeError(
            "Missing TG_API_ID or TG_API_HASH. "
            f"Create {root / '.env'} (see .env.example) or export TG_API_ID and TG_API_HASH."
        )

    api_id = int(raw_api_id) if raw_api_id.isdigit() else 0

    session_path = Path(
        os.environ.get("TG_SESSION_PATH", str(root / "my_personal_acc"))
    ).expanduser()
    db_path = Path(
        os.environ.get("TG_DB_PATH", str(root / "tg_fetch.db"))
    ).expanduser()
    media_dir = Path(
        os.environ.get("TG_MEDIA_DIR", str(root / "out" / "media"))
    ).expanduser()
    lock_path = Path(
        os.environ.get("TG_LOCK_PATH", str(root / ".tg_fetch.lock"))
    ).expanduser()

    tz_name = os.environ.get("TG_TZ", "UTC").strip() or "UTC"
    # Validate timezone early
    ZoneInfo(tz_name)

    resize_raw = os.environ.get("TG_MEDIA_RESIZE", "").strip()
    default_resize = int(resize_raw) if resize_raw.isdigit() and int(resize_raw) > 0 else None

    max_file_mb = float(os.environ.get("TG_MAX_FILE_MB", "15"))
    media_concurrency = max(1, int(os.environ.get("TG_MEDIA_CONCURRENCY", "4")))

    return Settings(
        base_dir=root,
        api_id=api_id,
        api_hash=api_hash,
        session_path=session_path,
        db_path=db_path,
        media_dir=media_dir,
        lock_path=lock_path,
        memory_json_path=root / "memory.json",
        projects_json_path=root / "projects.json",
        timezone=tz_name,
        default_resize=default_resize,
        max_file_mb=max_file_mb,
        media_concurrency=media_concurrency,
    )
