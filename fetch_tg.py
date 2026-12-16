"""Backward-compatible thin shim for tg-fetch v2 CLI."""
from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SRC_DIR = BASE_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tg_fetch.cli import main  # noqa: E402
from tg_fetch.config import load_settings  # noqa: E402

_settings = load_settings(base_dir=BASE_DIR, require_credentials=False)
SESSION_PATH = str(_settings.session_path)
MEMORY_FILE = _settings.memory_json_path
DEFAULT_MEDIA_DIR = _settings.media_dir


if __name__ == "__main__":
    main()
