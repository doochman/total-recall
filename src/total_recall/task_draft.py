"""Draft a card from one sentence, and groom a card on request. Every result is a *suggestion*: nothing is saved here.

``draft`` turns a sentence into a card in the schema: a title, a description with What is wrong, Do and Accept, a size, a badge and the
recommended model tier. A model writes it when one is configured (``llm.from_env``); the draft is then run through the linter and, if it has
errors, the model is asked once more with the problems. With no model, or when the model's answer cannot be used, a plain template is returned
and marked ``needs_work`` so a person knows the Accept line is theirs to write. ``duplicates`` needs no model. ``accept_line`` and ``split``
ask the model and return nothing when there is none.
"""
from __future__ import annotations

import re
from typing import Any

from . import llm, task_schema

SYSTEM = """You turn one sentence into a work card for a software backlog. Reply with ONE JSON object and nothing else:
{"title": "one line, imperative, names the thing that changes",
 "what_is_wrong": "one or two sentences: the problem, with evidence if the sentence has any",
 "do": "what to change, concretely",
 "accept": "a testable sentence: what is true when this is done, and how to check it",
 "size": "S" (days) | "M" (about a week) | "L" (weeks),
 "badge": "no-regret" | "big-ticket" | "fork" | "bug",
 "model_tier": "local" | "capable" | "frontier",
 "model_why": "one sentence"}
Rules: do not invent facts the sentence does not give; say so in what_is_wrong instead. A bug is a bug. A choice between ways to go is a fork.
model_tier is local only for a short mechanical change in one place that a command can check; frontier for design, security or anything with judgement."""

STOP = set("a an the to of in on for and or is are be it its this that with from as at by we you i can do not no into out up so".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", text.lower()) if len(w) > 2 and w not in STOP}


def template(sentence: str, project: str) -> dict[str, Any]:
    """The draft with no model: the sentence as the title and an Accept line left for a person to write."""
    title = re.sub(r"\s+", " ", sentence).strip().rstrip(".")
    title = title[:1].upper() + title[1:]
    return {"title": title[:140], "description": f"**What is wrong.** {sentence.strip()}\n\n**Do.** \n\n**Accept.** (to be written: what is true when this is done, and how to check it)\n",
            "metadata": {"project": project, "sprint": "later", "size": "M", "badge": "no-regret"}, "needs_work": True}


def _from_reply(reply: dict, project: str) -> dict[str, Any]:
    g = lambda k, d="": str(reply.get(k) or d).strip()  # noqa: E731
    desc = f"**What is wrong.** {g('what_is_wrong')}\n\n**Do.** {g('do')}\n\n**Accept.** {g('accept')}\n"
    meta = {"project": project, "sprint": "later", "size": g("size", "M") if g("size") in task_schema.SIZES else "M",
            "badge": g("badge") if g("badge") in task_schema.BADGES else "no-regret",
            "model_tier": g("model_tier") if g("model_tier") in task_schema.TIERS else "frontier", "model_why": g("model_why")}
    if meta["model_tier"] == "local":
        # A local-model card names a check and its files; a drafted card has neither yet, so it starts one tier up and a person moves it down once it has them.
        meta["model_tier"] = "capable"
        meta["model_why"] = (meta["model_why"] + " " if meta["model_why"] else "") + "A local model can take it once it has a check (accept_cmd) and files."
    return {"title": g("title")[:140], "description": desc, "metadata": meta}


def draft(sentence: str, project: str, ask: llm.Ask | None = None, model_name: str = "") -> dict[str, Any]:
    """A card drafted from ``sentence``: ``{card, problems, model, needs_work}``. Never raises for a missing or failing model."""
    sentence = (sentence or "").strip()
    if not sentence:
        raise ValueError("write a sentence first")
    if ask is None:
        found = llm.from_env()
        ask, model_name = found if found else (None, "")
    card = None
    if ask is not None:
        msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": f"Project: {project}\nSentence: {sentence}"}]
        for attempt in range(2):
            try:
                reply = llm.extract_json(ask(msgs))
            except Exception:
                reply = None
            if not reply or not str(reply.get("title") or "").strip():
                break
            card = _from_reply(reply, project)
            errs = [p for p in task_schema.lint({"title": card["title"], "description": card["description"], "status": "todo", "priority": 260, "metadata": card["metadata"]}) if p["level"] == "error"]
            if not errs:
                break
            msgs += [{"role": "assistant", "content": str(reply)}, {"role": "user", "content": "That card has problems: " + "; ".join(p["message"] for p in errs) + ". Reply with the corrected JSON."}]
            card = None if attempt == 1 else card
    needs_work = card is None
    if card is None:
        card, model_name = template(sentence, project), ""
    problems = task_schema.lint({"title": card["title"], "description": card["description"], "status": "todo", "priority": 260, "metadata": card["metadata"]})
    card.pop("needs_work", None)
    return {"card": card, "problems": problems, "model": model_name, "needs_work": needs_work or any(p["level"] == "error" for p in problems)}


def duplicates(tasks: list[dict[str, Any]], task_id: str, limit: int = 5) -> list[dict[str, Any]]:
    """The open cards whose titles and first lines overlap this one the most, by shared words. No model needed."""
    me = next((t for t in tasks if t["id"] == task_id), None)
    if me is None:
        return []
    mine = _words(me["title"] + " " + (me.get("description") or "")[:400])
    out = []
    for t in tasks:
        if t["id"] == task_id or t["status"] in ("done", "rejected"):
            continue
        theirs = _words(t["title"] + " " + (t.get("description") or "")[:400])
        if not mine or not theirs:
            continue
        score = len(mine & theirs) / len(mine | theirs)
        title_score = len(_words(me["title"]) & _words(t["title"])) / max(1, len(_words(me["title"]) | _words(t["title"])))
        out.append({"id": t["id"], "title": t["title"], "project": (t.get("metadata") or {}).get("project", ""), "score": round(max(score, title_score), 2)})
    return [o for o in sorted(out, key=lambda o: -o["score"])[:limit] if o["score"] >= 0.2]


def accept_line(task: dict[str, Any], ask: llm.Ask | None = None) -> str | None:
    """A suggested Accept line for a card that lacks a good one; None when no model is configured."""
    if ask is None:
        found = llm.from_env()
        ask = found[0] if found else None
    if ask is None:
        return None
    msgs = [{"role": "system", "content": 'Write the Accept line for a work card: one or two sentences saying what is true when it is done and how to check it, without inventing facts. Reply with JSON {"accept": "..."}.'},
            {"role": "user", "content": f"Title: {task['title']}\n\n{(task.get('description') or '')[:3000]}"}]
    try:
        reply = llm.extract_json(ask(msgs))
    except Exception:
        return None
    return str(reply.get("accept", "")).strip() or None if reply else None


def split(task: dict[str, Any], ask: llm.Ask | None = None) -> list[dict[str, str]] | None:
    """Two to four smaller cards that together are this one; None when no model is configured or its answer cannot be used."""
    if ask is None:
        found = llm.from_env()
        ask = found[0] if found else None
    if ask is None:
        return None
    msgs = [{"role": "system", "content": 'Split a work card into two to four smaller cards that each can be done and checked alone and together make the original. Reply with JSON {"cards": [{"title": "...", "accept": "..."}]}.'},
            {"role": "user", "content": f"Title: {task['title']}\n\n{(task.get('description') or '')[:3000]}"}]
    try:
        reply = llm.extract_json(ask(msgs))
    except Exception:
        return None
    cards = [{"title": str(c.get("title", "")).strip(), "accept": str(c.get("accept", "")).strip()} for c in (reply or {}).get("cards", []) if isinstance(c, dict)]
    cards = [c for c in cards if c["title"] and c["accept"]]
    return cards[:4] if len(cards) >= 2 else None
