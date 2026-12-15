"""Prompts from the board: a signature that proves a prompt card was written by the board for a person allowed to send one.

The Hive's API can be reachable from the network, so the loop service must never run a prompt just because a card says it is one:
anyone who can write a card could then run Claude on this computer. The board's server (the Explorer) signs the prompts it
accepts from a person allowed to send them, with a key only it and the loop service hold; the loop service runs a prompt card
only when its signature matches. The key lives in ~/.config/total-recall/prompt.key (mode 600), made by the loop service at its
first start; the Explorer reads it from TR_PROMPT_KEY_FILE or TR_PROMPT_KEY.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path

DEFAULT_FILE = Path.home() / ".config" / "total-recall" / "prompt.key"


def key(create: bool = False) -> bytes | None:
    raw = os.environ.get("TR_PROMPT_KEY")
    if raw:
        return raw.strip().encode()
    path = Path(os.environ.get("TR_PROMPT_KEY_FILE") or DEFAULT_FILE)
    try:
        return path.read_text().strip().encode() or None
    except OSError:
        if not create:
            return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(secrets.token_hex(32) + "\n")
    os.chmod(path, 0o600)
    return path.read_text().strip().encode()


def sign(k: bytes, card: str, project: str, tier: str, text: str) -> str:
    return hmac.new(k, f"{card}\n{project}\n{tier}\n{text}".encode(), hashlib.sha256).hexdigest()


def valid(k: bytes | None, card: str, project: str, tier: str, text: str, sig: str | None) -> bool:
    return bool(k and sig) and hmac.compare_digest(sign(k, card, project, tier, text), str(sig))
