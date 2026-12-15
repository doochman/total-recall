"""
total_recall._secrets
~~~~~~~~~~~~~~~~~~~~~
Encrypted, machine-local secret store.

Secrets (API keys, tokens) are stored in an AES-encrypted JSON file at:

    ~/.config/total-recall/secrets.enc

The encryption key is derived deterministically from this machine's
/etc/machine-id + username — so the file is unreadable on any other
machine and requires no user-managed password.

Usage
-----
    from total_recall._secrets import inject_into_environ, set_secret, get_secret

    # At server startup (safe to call every time, idempotent):
    inject_into_environ()          # loads all secrets → os.environ (non-clobbering)

    # CLI helpers:
    set_secret("GITHUB_TOKEN", "ghp_xxx")
    val = get_secret("GITHUB_TOKEN")   # None if not set
    list_secrets()                     # -> {"GITHUB_TOKEN": "ghp_xxx", ...}
    delete_secret("GITHUB_TOKEN")

Design notes
------------
- Uses Fernet symmetric encryption from the `cryptography` package (already a dep).
- Key derivation: SHA-256(machine_id + ":" + username), base64-url-encoded.
  This is machine-binding, not a cryptographic secret.  The goal is to prevent
  accidental disclosure in dotfiles / synced dirs, not to resist an attacker with
  filesystem access (who could equally read from /etc/machine-id).
- Never clobbers an env var that the user already set — inject_into_environ() uses
  os.environ.setdefault(), so explicit env vars always win.
- The secrets file is NOT in the project directory; it lives in ~/.config/ so AI
  coding agents can never accidentally overwrite or delete it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import pathlib
import platform
from typing import Dict

log = logging.getLogger(__name__)

# ── File location ─────────────────────────────────────────────────────────────
_DEFAULT_SECRETS_PATH = pathlib.Path.home() / ".config" / "total-recall" / "secrets.enc"


def _secrets_path() -> pathlib.Path:
    """Return the path to the encrypted secrets file (overridable via env)."""
    override = os.environ.get("TOTAL_RECALL_SECRETS_FILE", "")
    return pathlib.Path(override) if override else _DEFAULT_SECRETS_PATH


# ── Key derivation ────────────────────────────────────────────────────────────

def _derive_key() -> bytes:
    """
    Derive a 32-byte Fernet key from this machine's identity.

    The key is deterministic — same machine always produces the same key —
    so no key management is required.  This provides at-rest obfuscation
    rather than strong cryptographic secrecy.
    """
    # Try /etc/machine-id first (Linux), fall back to hostname
    machine_id = ""
    for candidate in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            machine_id = pathlib.Path(candidate).read_text().strip()
            break
        except OSError:
            pass
    if not machine_id:
        machine_id = platform.node()

    username = os.environ.get("USER", os.environ.get("USERNAME", "unknown"))
    raw = f"total-recall:{machine_id}:{username}".encode()
    digest = hashlib.sha256(raw).digest()
    return base64.urlsafe_b64encode(digest)


# ── Fernet helpers ────────────────────────────────────────────────────────────

def _fernet():
    """Return a Fernet instance.  Import lazily so the module loads without cryptography."""
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise RuntimeError(
            "The 'cryptography' package is required for the secrets store.\n"
            "Install it with:  pip install cryptography"
        ) from exc
    return Fernet(_derive_key())


def _load_raw() -> Dict[str, str]:
    """Load and decrypt the secrets file.  Returns {} if it doesn't exist or is corrupt."""
    path = _secrets_path()
    if not path.exists():
        return {}
    try:
        ciphertext = path.read_bytes()
        plaintext  = _fernet().decrypt(ciphertext)
        return json.loads(plaintext)
    except Exception as exc:
        log.warning("total-recall secrets: could not read %s: %s", path, exc)
        return {}


def _save_raw(data: Dict[str, str]) -> None:
    """Encrypt and write secrets to disk."""
    path = _secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    plaintext  = json.dumps(data).encode()
    ciphertext = _fernet().encrypt(plaintext)
    # Write atomically via a temp file
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(ciphertext)
    tmp.replace(path)
    path.chmod(0o600)   # owner read/write only


# ── Public API ────────────────────────────────────────────────────────────────

def set_secret(name: str, value: str) -> None:
    """Store (or update) a named secret."""
    data = _load_raw()
    data[name.upper()] = value
    _save_raw(data)


def get_secret(name: str) -> str | None:
    """Retrieve a named secret.  Returns None if not set."""
    return _load_raw().get(name.upper())


def delete_secret(name: str) -> bool:
    """Remove a named secret.  Returns True if it existed."""
    data = _load_raw()
    key  = name.upper()
    if key not in data:
        return False
    del data[key]
    _save_raw(data)
    return True


def list_secrets() -> Dict[str, str]:
    """Return all stored secrets (name → value)."""
    return _load_raw()


def inject_into_environ() -> None:
    """
    Load every stored secret into os.environ using setdefault() — meaning
    an already-set env var always wins over the stored value.

    Call this once at process startup before any other code reads env vars.
    """
    for name, value in _load_raw().items():
        os.environ.setdefault(name, value)
