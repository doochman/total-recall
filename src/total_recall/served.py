"""Links that work for everyone on the board, not only on the host's machine.

Cards are often written on the host's desk, by the host and by agents running there, so their links say
``http://localhost:5210/...``. Behind ``tailscale serve`` each local port has a served port on the board's host name, and a
partner on another machine can only reach that one. The board already rewrote such links for a viewer away from the desk, but
only for the ports that viewer had typed into their own browser (``tr-served``). The host now says it once, on the server:

    TR_BOARD_SERVED='{"5210": 10000, "5300": 8444}'     local port -> served port
    TR_BOARD_PUBLIC_URL=https://desk.tailnet.ts.net:8443  where the board is served (its host name is used)

The board reads the map from ``GET /settings`` (a browser's own ``tr-served`` still wins), and a context pack, which an agent on a
partner's machine reads before it starts a card, has its local links rewritten the same way. Nothing stored changes.
"""
from __future__ import annotations

import json
import os
import re
from typing import Mapping
from urllib.parse import urlparse

_LOCAL = re.compile(r"\bhttps?://(?:localhost|127\.0\.0\.1):(\d{2,5})(?=[/?#\s)\]>\"'`]|$)")


def ports(env: Mapping[str, str] | None = None) -> dict[str, int]:
    """The host's map of local port to served port (``TR_BOARD_SERVED``), checked: anything that is not port to port is dropped."""
    raw = (os.environ if env is None else env).get("TR_BOARD_SERVED", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    out: dict[str, int] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            try:
                local, served = int(str(k)), int(str(v))
            except ValueError:
                continue
            if 0 < local < 65536 and 0 < served < 65536:
                out[str(local)] = served
    return out


def public_host(env: Mapping[str, str] | None = None) -> str | None:
    """The board's served host name, from ``TR_BOARD_PUBLIC_URL`` (None when it is not set or not an http(s) address)."""
    url = urlparse((os.environ if env is None else env).get("TR_BOARD_PUBLIC_URL", "").strip())
    return url.hostname if url.scheme in ("http", "https") and url.hostname else None


def rewrite(text: str, env: Mapping[str, str] | None = None) -> str:
    """``text`` with each ``http://localhost:<port>`` whose port the host mapped pointed at ``https://<public host>:<served port>``.
    Unmapped ports, and everything when the map or the host name is missing, stay as they are."""
    mapped, host = ports(env), public_host(env)
    if not text or not mapped or not host:
        return text
    return _LOCAL.sub(lambda m: f"https://{host}:{mapped[m.group(1)]}" if m.group(1) in mapped else m.group(0), text)
