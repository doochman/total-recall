"""A small, dependency-free way to ask a model for one reply: Ollama, any OpenAI-compatible server, or Anthropic.

Shared by the backlog runner (a model that works cards) and the drafting helpers (a model that writes or grooms a card). ``from_env`` reads
``TOTAL_RECALL_LLM_PROVIDER`` (default ``ollama``), ``TOTAL_RECALL_LLM_MODEL``, ``TOTAL_RECALL_LLM_URL`` and, for Anthropic, ``ANTHROPIC_API_KEY``;
it returns ``None`` when no model is configured or reachable, and every caller has a plain fallback for that.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Callable

Ask = Callable[[list], str]


def _post(url: str, body: dict, headers: dict | None = None, timeout: int = 600) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"model endpoint {e.code}: {e.read().decode('utf8', 'replace')[:300]}") from None


def make_model(provider: str, model: str, endpoint: str | None = None, num_ctx: int = 8192, timeout: int = 600, key: str | None = None) -> Ask:
    """A function from the conversation so far (a list of {role, content}) to the model's reply text, asked for JSON.
    ``key`` overrides the provider's key from the environment (a person's own key, see ``for_person``)."""
    if provider == "ollama":
        base = (endpoint or "http://localhost:11434").rstrip("/")
        return lambda msgs: _post(f"{base}/api/chat", {"model": model, "messages": msgs, "stream": False, "format": "json",
                                                       "options": {"num_ctx": num_ctx, "temperature": 0}}, timeout=timeout)["message"]["content"]
    if provider == "openai":
        base = (endpoint or ("https://api.openai.com/v1" if key else "http://localhost:8080/v1")).rstrip("/")
        key = key or os.environ.get("OPENAI_API_KEY", "none")
        return lambda msgs: _post(f"{base}/chat/completions", {"model": model, "messages": msgs, "temperature": 0, "response_format": {"type": "json_object"}},
                                  {"Authorization": f"Bearer {key}"}, timeout)["choices"][0]["message"]["content"]
    if provider == "anthropic":
        key = key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")

        def ask(msgs: list) -> str:
            system = "\n".join(m["content"] for m in msgs if m["role"] == "system")
            rest = [m for m in msgs if m["role"] != "system"]
            r = _post((endpoint or "https://api.anthropic.com") + "/v1/messages", {"model": model, "max_tokens": 2000, "system": system, "messages": rest},
                      {"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout)
            if r.get("stop_reason") == "refusal":
                raise RuntimeError("the model declined this request")
            return "".join(b.get("text", "") for b in r.get("content") or [] if b.get("type") == "text")

        return ask
    raise RuntimeError(f"unknown provider {provider}")


# The providers a person may choose for themselves, with their own key. The addresses are fixed here: a person never names
# an endpoint, so a key cannot be sent anywhere else and the board's server cannot be pointed at an address on its network.
PROVIDERS: dict[str, dict] = {
    "anthropic": {"label": "Claude (Anthropic)", "kind": "anthropic", "endpoint": "https://api.anthropic.com", "default": "claude-opus-5-5",
                  "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"], "keys": "https://console.anthropic.com/settings/keys"},
    "openai": {"label": "OpenAI", "kind": "openai", "endpoint": "https://api.openai.com/v1", "default": "", "models": [],
               "keys": "https://platform.openai.com/api-keys"},
    "openrouter": {"label": "OpenRouter (many models, one key)", "kind": "openai", "endpoint": "https://openrouter.ai/api/v1", "default": "",
                   "models": [], "keys": "https://openrouter.ai/keys"},
}


def for_person(provider: str, model: str, key: str, timeout: int = 120) -> tuple[Ask, str]:
    """A person's own model: one of PROVIDERS, their model name and their key. Raises ValueError for a choice that cannot work."""
    spec = PROVIDERS.get(provider)
    if spec is None:
        raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
    model = (model or spec["default"]).strip()
    if not model or len(model) > 120 or not re.fullmatch(r"[A-Za-z0-9._:/@+-]+", model):
        raise ValueError("write the model's name as your provider lists it")
    key = (key or "").strip()
    if len(key) < 8 or len(key) > 400 or any(c.isspace() for c in key):
        raise ValueError("paste your API key for this provider")
    return make_model(spec["kind"], model, spec["endpoint"], timeout=timeout, key=key), f"{provider}:{model}"


def from_env() -> tuple[Ask, str] | None:
    """The model the Hive was configured with, and its name; None when there is none."""
    model = os.environ.get("TOTAL_RECALL_LLM_MODEL", "")
    url = os.environ.get("TOTAL_RECALL_LLM_URL", "")
    provider = os.environ.get("TOTAL_RECALL_LLM_PROVIDER", "ollama")
    if not model or (provider == "ollama" and not url):
        return None
    try:
        return make_model(provider, model, url or None, timeout=120), f"{provider}:{model}"
    except RuntimeError:
        return None


def extract_json(text: str) -> dict | None:
    """The first JSON object in a reply, tolerating a code fence and chatter around it."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                esc = (c == "\\") and not esc
                if c == '"' and not esc:
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                        return obj if isinstance(obj, dict) else None
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None
