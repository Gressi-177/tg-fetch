"""Backward-compatible thin shim delegating to `tg-fetch sync` (profile=pm).

Usage:
    .venv/bin/python pm_new.py
    .venv/bin/python pm_new.py --commit PROJECT ID
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SRC_DIR = BASE_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tg_fetch.cli import main as cli_main  # noqa: E402


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) >= 3 and args[0] == "--commit":
        cli_main(["sync", "commit", args[1], args[2]])
    else:
        cli_main(["sync", "pull", "--profile", "pm", "--resize", "1280", *args])


if __name__ == "__main__":
    main()
