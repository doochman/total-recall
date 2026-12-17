"""Is a card specific enough for a small local model? (``tr ready <id>``)

The one local-model success needed a card that named the exact change; two earlier attempts on a vaguer version failed. This is that
lesson as a checklist, so a person (or the drafting model) is told what a card lacks before a small model wastes three tries on it.
A card is ready when ALL of these hold; ``check`` lists what does not:

* its size is S;
* it names the files it touches (a path with an extension, in the description);
* it has a check command (``metadata.accept_cmd``) that is allowed to run here (a person trusted it: ``tr trust``);
* its Do names a change rather than a goal: it contains a code span, or a quoted before and after;
* its description fits the prompt limit (``PROMPT_MAX`` characters, as in tools/loopd.py).

Not checked: that a long file's range is named (this needs the repository). A decision card or a closed card is never "ready".
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

PROMPT_MAX = 4000   # tools/loopd.py PROMPT_MAX
FILE = re.compile(r"[\w./-]+\.(?:py|js|ts|tsx|html|css|md|json|ya?ml|sh|toml|sql|txt)\b")
CODE_SPAN = re.compile(r"`[^`\n]{3,}`")
QUOTED = re.compile(r"[\"“«][^\"”»\n]{3,}[\"”»]")
DO = re.compile(r"\*\*Do\.?\*\*:?\s*(.+?)(?=\n\s*\*\*[A-Z][^*]*\*\*|\Z)", re.S)


def trusted_checks(text: str) -> set[str]:
    """The sha256 column of the trust file (``<sha256>  <command>`` per line)."""
    return {ln.split(None, 1)[0] for ln in text.splitlines() if ln.strip()}


def check(card: dict[str, Any], trusted: set[str]) -> list[str]:
    """What the card lacks for a small local model; empty means ready."""
    meta = card.get("metadata") or {}
    desc = card.get("description") or ""
    if meta.get("kind") == "decide" or meta.get("decision") or card.get("status") in ("done", "rejected"):
        return ["it is a decision or already closed: a model does not take it"]
    missing: list[str] = []
    if str(meta.get("size") or "").upper() != "S":
        missing.append(f"size is {meta.get('size') or 'not set'}: split it until each piece is S")
    if not FILE.search(desc):
        missing.append("it names no file: say which files change (path with extension, a line range for a long one)")
    cmd = str(meta.get("accept_cmd") or "").strip()
    if not cmd:
        missing.append("no check command (metadata.accept_cmd): a model cannot tell whether it is done")
    elif hashlib.sha256(cmd.encode()).hexdigest() not in trusted:
        missing.append(f"its check is not trusted on this machine: tr trust {str(card.get('id') or '<id>')[:8]}   ({cmd})")
    m = DO.search(desc)
    if not m:
        missing.append("no **Do.** section: say what to change")
    elif not (CODE_SPAN.search(m.group(1)) or QUOTED.search(m.group(1))):
        missing.append("its Do states a goal, not a change: put the exact code in a code span, or the quoted before and after")
    if len(desc) > PROMPT_MAX:
        missing.append(f"the description is {len(desc)} characters; a prompt takes {PROMPT_MAX}")
    return missing
