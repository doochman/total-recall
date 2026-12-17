"""Secrets never enter the record.

Card text and comments are read by every person and agent on a board, exported, sent by webhooks and compiled into AGENTS.md,
and the revision history keeps every earlier version. A key or password pasted into a card, or echoed by an agent's tool output
into its evidence, would live in all of those places. So the one write path for each (``task_ops`` for titles and descriptions,
``task_notes`` for comments, ``task_decisions`` for a decision's words) runs the text through :func:`redact` first, and the
ledger records that something was taken out, and what kind, never the value.

It looks only for shapes that are secrets with little doubt: provider key formats, private key blocks, JWTs, a password inside a
URL, and a value assigned to a name that says it is a password, secret, token or key. Placeholders (``$HIVE_SECRET``, ``<token>``,
``${KEY}``, ``***``) and plain words are left alone. It is a safety net, not a scanner: rotating a leaked secret is still a person's job.
"""
from __future__ import annotations

import re

MARK = "[redacted: {}]"

# Order matters: the more specific shape first (an Anthropic key also starts with "sk-").
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}")),
    ("Stripe key", re.compile(r"\b[rs]k_live_[0-9A-Za-z]{16,}")),
    ("Databricks token", re.compile(r"\bdapi[0-9a-f]{32}(?:-\d+)?\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
]

# user:password@ inside a URL: only the password goes.
_URL_PASSWORD = re.compile(r"(?P<head>[a-z][a-z0-9+.\-]*://[^/\s:@]+:)(?P<value>[^/\s@]{3,})(?=@)", re.I)

# NAME = value, NAME: value, "name": "value", where the name ENDS in a word that says it holds a secret (DB_PASSWORD, api_key,
# HIVE_SECRET; not TOKEN_URL, tokenizer, secretName or PRIVATE_KEY_PATH) and the value looks like one: at least eight characters,
# letters and digits both, no bracket, a slash only in a long base64-like value (so not a URL, a path or a call), and not a placeholder.
_ASSIGNED = re.compile(
    r"(?P<head>\b[\w.\-]*?(?:password|passwd|pwd|secret|token|api[_\-]?key|access[_\-]?key|private[_\-]?key)\b[\"']?\s*[:=]\s*[\"']?)"
    r"(?P<value>(?![$<{*\[%~])[^\s\"'`,;)]{8,})",
    re.I,
)
_LOOKS_SECRET = re.compile(r"^(?=.*[0-9])(?=.*[A-Za-z])[^\\()]+$")


def _secret_value(value: str) -> bool:
    """Letters and digits, no bracket; a slash only inside a long base64-like value (an AWS secret key has them), never in a URL or a path."""
    if not _LOOKS_SECRET.match(value):
        return False
    if "/" in value:
        return len(value) >= 20 and "://" not in value and not value.startswith(("/", "~", "."))
    return True
_PLACEHOLDER = re.compile(r"^(?:x+|\*+|\.+|changeme|example\w*|your[\w\-]*|redacted\w*|none|null|true|false)$", re.I)


def redact(text: str) -> tuple[str, list[str]]:
    """Return ``(text with secrets replaced, the kinds found, each once, in order)``. Text without secrets comes back unchanged."""
    if not text:
        return text, []
    found: list[str] = []

    def mark(kind: str) -> str:
        if kind not in found:
            found.append(kind)
        return MARK.format(kind)

    for kind, pattern in _PATTERNS:
        def one(_m: re.Match[str], k: str = kind) -> str:
            return mark(k)
        text = pattern.sub(one, text)
    text = _URL_PASSWORD.sub(lambda m: m.group("head") + mark("password in a URL"), text)

    def assigned(m: re.Match[str]) -> str:
        value = m.group("value")
        if value.startswith("[redacted") or _PLACEHOLDER.match(value) or not _secret_value(value):
            return m.group(0)
        return m.group("head") + mark("password or token")

    text = _ASSIGNED.sub(assigned, text)
    return text, found


def redact_text(text: str | None) -> str | None:
    """Just the cleaned text (``None`` stays ``None``)."""
    return None if text is None else redact(text)[0]
