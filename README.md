# tg-fetch

[![License: MIT](https://img.shields.io/badge/License-MIT-38bdf8.svg)](./LICENSE)
[![Python >=3.11](https://img.shields.io/badge/Python-%3E%3D3.11-3776ab.svg)](https://www.python.org)
[![SQLite FTS5](https://img.shields.io/badge/Search-SQLite%20FTS5-34d399.svg)](#key-features)
[![MCP Server](https://img.shields.io/badge/MCP-10%20Read--Only%20Tools-a78bfa.svg)](#key-features)

**Local-first Telegram Intelligence CLI, Incremental Sync Engine & MCP Server for AI Agents.**

`tg-fetch` equips AI agents (Claude Code, Codex, Antigravity, Cursor, Orca) and personal automation workflows to read, search, digest, and incrementally sync Telegram conversations (groups, forum supergroups, channels, DMs, and Saved Messages) with rich context, local SQLite FTS5 caching, automatic secret redaction, and a native read-only MCP server.

---

## Key Features

- **Universal Target & Link Resolution**
  - Accepts private links (`t.me/c/<chat>/<topic>/<msg>`), public links (`t.me/<username>/<msg>`), `?thread=<id>`, `@username`, `me` (Saved Messages), saved aliases, numeric IDs, and fuzzy chat names.
  - Automatically hides legacy basic groups migrated to supergroups (`migrated_to`).
  - Discovers and caches **Forum Topics** (`tg-fetch topics <target>`), enabling topic lookup by title (`--topic "Backend"`).
- **Rich Conversational Context for LLMs**
  - Configurable local timezone (`TG_TZ`, e.g., `UTC`, `Asia/Ho_Chi_Minh`, `America/New_York`).
  - Full sender identity (`Full Name (@username)`), **reply chains with resolved source snippets**, **forwarded origins**, **reactions**, `edited`/`pinned` flags, and auto-generated **clickable Telegram deep links**.
  - Flexible filters: `--since`, `--until`, `--after-id`, `--before-id`, `--around <id> --window N`, `--from`, `--query`, `--pinned`, `--has-media`, `--exclude-bots`.
- **Local SQLite Store + FTS5 Search**
  - Persists chats, forum topics, aliases, messages, and sync cursors in `tg_fetch.db` (auto-migrates legacy `memory.json` and `projects.json` on first run).
  - Instant offline full-text search with Unicode diacritic folding (`tg-fetch search "<query>"`).
- **Multimodal Media Pipeline**
  - Fast MTProto downloads via `cryptg` and bounded concurrent workers (`asyncio.Semaphore`).
  - Optional image resizing (`--resize 1280`) via Pillow to reduce disk usage and vision token cost.
  - Size-capped document downloads with inline text/PDF previews (`--files --preview-docs`), optional voice/audio transcription hook (`--transcribe`), and cache pruning (`tg-fetch media prune`).
- **Unified Incremental Sync Engine (Two-Phase Commit)**
  - Syncs multiple projects/channels over a single shared Telethon session guarded by a cross-process `flock` file lock and automatic `FloodWaitError` backoff.
  - Two-phase commit (`tg-fetch sync pull` followed by `tg-fetch sync commit <name> <max_id>`) guarantees no missed messages if downstream processing fails.
- **AI-Native Safety & MCP Server**
  - `--redact-secrets`: detects and redacts API keys (AWS, OpenAI, Anthropic, GitHub, Stripe, Slack, Telegram bot tokens), Bearer JWTs, database URLs with credentials, PEM private keys, and `.env` assignments before output reaches an LLM context window.
  - `--untrusted-wrap`: wraps output in `<untrusted_telegram_data>` tags to mitigate prompt injection.
  - `tg-fetch mcp`: strictly read-only (plus cursor commit & alias management) stdio MCP server compatible with `mcp` v1 and v2.

---

## Installation

### 1. Clone & configure credentials

```bash
git clone https://github.com/Gressi-177/tg-fetch.git
cd tg-fetch
cp .env.example .env
chmod 600 .env
```

Edit `.env` and fill in `TG_API_ID` and `TG_API_HASH` obtained from [my.telegram.org](https://my.telegram.org). Optionally set `TG_TZ` (for example `TG_TZ=Asia/Ho_Chi_Minh`).

### 2. Install the package

Inside a local virtual environment:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[mcp]"
```

Or install globally as a CLI command via `uv`:

```bash
uv tool install -e . --with mcp
```

Optional voice/audio transcription support (`mlx-whisper` on Apple Silicon, `faster-whisper` elsewhere):

```bash
.venv/bin/pip install -e ".[mcp,voice]"
```

### 3. Authenticate your Telegram session

```bash
tg-fetch chats sync
```

Enter your phone number (with country code), the OTP code sent to Telegram, and your 2FA password if enabled. The authenticated session is stored locally in `my_personal_acc.session`.

---

## Agent Integration

### Global Agent Skill (Codex, Claude Code, Antigravity, Orca)

Symlink the repository into your skills directory:

```bash
mkdir -p ~/.agents/skills
ln -s /path/to/tg-fetch ~/.agents/skills/tg-fetch
```

### MCP Server Configuration

Add `tg-fetch` as a stdio MCP server in your client configuration:

```json
{
  "mcpServers": {
    "tg-fetch": {
      "command": "/path/to/tg-fetch/.venv/bin/tg-fetch",
      "args": ["mcp"]
    }
  }
}
```

Exposed MCP tools (all message-returning tools enable secret redaction and untrusted-data framing by default):
- `tg_list_chats`, `tg_sync_chats`, `tg_list_topics`
- `tg_fetch_messages`, `tg_search_messages`, `tg_digest`
- `tg_sync_status`, `tg_sync_pull`, `tg_sync_commit`, `tg_set_alias`

---

## CLI Usage

### Chats & Forum Topics

```bash
# Sync dialogs from Telegram into SQLite (add --include-dms for DMs and bots)
tg-fetch chats sync

# List cached chats offline
tg-fetch chats list --kind supergroup --search "eng"

# Discover forum topics for a supergroup
tg-fetch topics "acme-eng" --refresh
```

### Fetching Messages

```bash
# Fetch last 24h grouped by forum topic as Markdown with secret redaction
tg-fetch fetch "acme-eng" --since 24h --group-by topic --format md --redact-secrets

# Fetch by forum topic title
tg-fetch fetch "acme-eng" --topic "Backend" --limit 80

# Fetch surrounding context (+-15 messages) around a specific message
tg-fetch fetch "https://t.me/c/1234567890/2781" --around 2781 --window 15 --format md

# Download photos resized to 1280px + documents with text/PDF preview
tg-fetch fetch "acme-eng" --limit 50 --media --resize 1280 --files --preview-docs

# Export structured JSONL
tg-fetch fetch "acme-eng" --since 7d --format jsonl --out messages.jsonl
```

### Search & Digests

```bash
# Instant offline full-text search (SQLite FTS5)
tg-fetch search "payment gateway" --chat "acme-eng"

# Server-side Telegram search
tg-fetch search "invoice" --chat "acme-eng" --remote --limit 30

# Topic-grouped 24h digest
tg-fetch digest "acme-eng" --since 24h --group-by topic --media
```

### Incremental Multi-Chat Sync (Two-Phase Commit)

```bash
# Register a sync target
tg-fetch sync add Acme -1001234567890 --profile pm --notes "/path/to/notes/Acme"

# Inspect saved cursors
tg-fetch sync status

# Pull unread messages without advancing cursors
tg-fetch sync pull --profile pm --resize 1280 --group-by topic --untrusted-wrap --format md

# Advance cursor only after downstream notes/tasks are saved
tg-fetch sync commit Acme 4712
```

See [examples/daily_pm_prompt.md](examples/daily_pm_prompt.md) for a complete daily AI PM automation prompt template.

### Aliases & Media Cache Management

```bash
tg-fetch alias set eng-general "https://t.me/c/1234567890/1"
tg-fetch alias list

# Preview and prune old or oversized cached media
tg-fetch media prune --older-than 30d --max-size-mb 200 --dry-run
tg-fetch media prune --older-than 30d --max-size-mb 200
```

---

## Backward Compatibility

`fetch_tg.py` and `pm_new.py` remain as thin shims delegating to `tg_fetch.cli`, preserving existing scripts and cron jobs without modification.

---

## Development & Testing

```bash
.venv/bin/pip install -e ".[mcp,dev]"
.venv/bin/pytest -v
```

---

## Security Notes

`.gitignore` excludes all local credentials, sessions, databases, and personal configs:
- `.env` (`TG_API_ID`, `TG_API_HASH`)
- `*.session`, `*.session-journal`, `.tg_fetch.lock`
- `tg_fetch.db*`, `memory.json`, `projects.json`, `daily_prompt.md`
- `out/`, `group_messages.txt`

---

## Author & Related MCP Infrastructure

Built by **Doan Tran (`@trvdo`)** — [Portfolio & Interactive Engineering Notes](https://trvdo.vercel.app/notes).

- **[stagecraft](https://github.com/Gressi-177/stagecraft)** — `<80ms` Git-synced SQLite FTS5 UI Vault & 6-tool MCP server eliminating AI UI slop.
- **[orca-flow](https://github.com/Gressi-177/orca-flow)** — Zero-dependency multi-agent engineering CLI with `PreToolUse` guards, `<=300`-line ratchets & `git patch-id` seals.
- **[busynezz.com](https://busynezz.com)** — Live commercial AI social growth SaaS & Remote MCP server for ChatGPT and Claude.

Licensed under the [MIT License](./LICENSE).
