from __future__ import annotations

import re

# Ordered from most specific/multi-line patterns to generic key-value assignments.
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "PRIVATE_KEY",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.MULTILINE,
        ),
    ),
    (
        "AWS_ACCESS_KEY",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ),
    (
        "ANTHROPIC_KEY",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "OPENAI_KEY",
        re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}\b"),
    ),
    (
        "GITHUB_TOKEN",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    ),
    (
        "GITLAB_TOKEN",
        re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "SLACK_TOKEN",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ),
    (
        "HF_TOKEN",
        re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "STRIPE_KEY",
        re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"),
    ),
    (
        "TG_BOT_TOKEN",
        re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{32,}\b"),
    ),
    (
        "BEARER_JWT",
        re.compile(r"\bBearer\s+[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    (
        "DB_URL",
        re.compile(
            r"\b(?:postgres|postgresql|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp)://[^:\s/@]+:[^@\s]+@[^\s]+",
            re.IGNORECASE,
        ),
    ),
    (
        "ENV_SECRET",
        re.compile(
            r"(?im)(?P<prefix>\b[A-Z0-9_]*(?:API_KEY|API_HASH|API_SECRET|SECRET_KEY|ACCESS_TOKEN|REFRESH_TOKEN|AUTH_TOKEN|PRIVATE_KEY|CLIENT_SECRET|DB_PASS(?:WORD)?|PASSWORD|PASSWD|WEBHOOK_SECRET)\s*[:=]\s*)(?P<val>['\"]?[A-Za-z0-9+/=._:@$-]{8,}['\"]?)"
        ),
    ),
]


def redact_text(text: str, msg_id: int | None = None) -> tuple[str, int]:
    """Redact detected credentials/secrets from text. Returns (redacted_text, match_count)."""
    if not text:
        return text, 0

    total = 0
    suffix = f" in msg #{msg_id}" if msg_id is not None else ""
    out = text

    for kind, pattern in _SECRET_PATTERNS:
        if kind == "ENV_SECRET":
            def _repl_env(m: re.Match[str]) -> str:
                nonlocal total
                val = m.group("val").strip("'\"")
                # Avoid redacting obvious placeholders or already-redacted tags
                if val.startswith("[REDACTED:") or val.lower() in {
                    "changeme",
                    "your_api_hash_here",
                    "your_key_here",
                    "example",
                    "placeholder",
                    "none",
                    "null",
                    "true",
                    "false",
                }:
                    return m.group(0)
                total += 1
                return f"{m.group('prefix')}[REDACTED:{kind}{suffix}]"

            out = pattern.sub(_repl_env, out)
        else:
            def _repl(m: re.Match[str], _kind: str = kind) -> str:
                nonlocal total
                total += 1
                return f"[REDACTED:{_kind}{suffix}]"

            out = pattern.sub(_repl, out)

    return out, total
