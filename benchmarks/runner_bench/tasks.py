"""The benchmark tasks. Editing tasks are Total Recall cards (title, description, files, accept_cmd) plus a reference
solution used only by ``run.py --selfcheck`` to prove each task can be solved and that its check fails before the change.
Non-editing tasks carry a prompt and a checker function."""
from __future__ import annotations

import json
import random
import re

CMD = "python3 -m unittest tests.test_t{n}"


def _edit(n, kind, title, do, accept, files, solution):
    return {"id": f"T{n}", "kind": kind, "editing": True, "title": title,
            "description": f"**What is wrong.** {title}\n\n**Do.** {do}\n\n**Accept.** {accept}",
            "files": files, "accept_cmd": CMD.format(n=n), "solution": solution}


EDITING = [
    # ---- exact one-line edits, the change written out ----
    _edit("01", "exact", "Raise the default timeout from 30 to 60",
          "In tiny/config.py line 4, change `DEFAULT_TIMEOUT = 30` to `DEFAULT_TIMEOUT = 60`. Change nothing else.",
          "`python3 -m unittest tests.test_t01` passes.",
          ["tiny/config.py"], [("tiny/config.py", "DEFAULT_TIMEOUT = 30", "DEFAULT_TIMEOUT = 60")]),
    _edit("02", "exact", "End the sign-in greeting with an exclamation mark",
          "In tiny/greet.py line 6, change `return f\"Hello, {name}\"` to `return f\"Hello, {name}!\"`. Change nothing else.",
          "`python3 -m unittest tests.test_t02` passes.",
          ["tiny/greet.py"], [("tiny/greet.py", 'return f"Hello, {name}"', 'return f"Hello, {name}!"')]),
    _edit("03", "exact", "Retry on 503 and 504 as well",
          "In tiny/status.py line 3, change `RETRYABLE = (500, 502)` to `RETRYABLE = (500, 502, 503, 504)`. Change nothing else.",
          "`python3 -m unittest tests.test_t03` passes.",
          ["tiny/status.py"], [("tiny/status.py", "RETRYABLE = (500, 502)", "RETRYABLE = (500, 502, 503, 504)")]),
    # ---- small bug fixes: failing test, fix not spelled out ----
    _edit("04", "bugfix", "mean() crashes on an empty list",
          "`tiny.stats.mean([])` raises ZeroDivisionError. It should return 0.0 for an empty list and behave as before otherwise. The function is in tiny/stats.py.",
          "`python3 -m unittest tests.test_t04` passes.",
          ["tiny/stats.py"], [("tiny/stats.py", "    return sum(values) / len(values)", "    return sum(values) / len(values) if values else 0.0")]),
    _edit("05", "bugfix", "page() returns the wrong slice: page 1 is the second page",
          "Pages are numbered from 1, but `page(list(range(10)), 1, 3)` returns `[3, 4, 5]` instead of `[0, 1, 2]`, and the last page comes back empty. The function is in tiny/paging.py. Page numbers past the end should give an empty list.",
          "`python3 -m unittest tests.test_t05` passes.",
          ["tiny/paging.py"], [("tiny/paging.py", "start = number * size", "start = (number - 1) * size")]),
    # ---- two-file changes ----
    _edit("06", "twofile", "Show invoice prices as dollars, using a shared money formatter",
          "Add `format_cents(cents: int) -> str` to tiny/money.py (1250 gives \"$12.50\", 5 gives \"$0.05\"), and make `render_line` in tiny/invoice.py use it for the price, so a line reads `Tea: $12.50`.",
          "`python3 -m unittest tests.test_t06` passes.",
          ["tiny/money.py", "tiny/invoice.py"],
          [("tiny/money.py", "def add_cents", 'def format_cents(cents: int) -> str:\n    return f"${cents // 100}.{cents % 100:02d}"\n\n\ndef add_cents'),
           ("tiny/invoice.py", 'return f"{name}: {price_cents / 100}"', 'return f"{name}: {format_cents(price_cents)}"'),
           ("tiny/invoice.py", '"""Invoice text."""\n', '"""Invoice text."""\nfrom tiny.money import format_cents\n')]),
    _edit("07", "twofile", "Charge tax at checkout",
          "`calc.total` in tiny/calc.py should take an optional second argument `tax_rate` (default 0.0) and return the sum with the tax added, rounded to whole cents. `checkout` in tiny/cart.py should pass its `TAX_RATE` to it. So `checkout([1000, 500])` is 1800.",
          "`python3 -m unittest tests.test_t07` passes.",
          ["tiny/calc.py", "tiny/cart.py"],
          [("tiny/calc.py", "def total(prices: list[int]) -> int:", "def total(prices: list[int], tax_rate: float = 0.0) -> int:"),
           ("tiny/calc.py", "    return sum(prices)", "    return round(sum(prices) * (1 + tax_rate))"),
           ("tiny/cart.py", "calc.total(prices)", "calc.total(prices, TAX_RATE)")]),
    # ---- find where X is defined and rename it (no files named) ----
    _edit("08", "rename", "Rename fetch_user_name to get_user_name everywhere",
          "The function `fetch_user_name` should be called `get_user_name`. Find where it is defined and rename it, and update everything in the package that uses it. Leave nothing under the old name.",
          "`python3 -m unittest tests.test_t08` passes.",
          [],
          [("tiny/users.py", "def fetch_user_name", "def get_user_name"),
           ("tiny/profile.py", "import fetch_user_name", "import get_user_name"), ("tiny/profile.py", "{fetch_user_name(user_id)}", "{get_user_name(user_id)}"),
           ("tiny/report.py", "users.fetch_user_name", "users.get_user_name"),
           ("tiny/audit.py", "import fetch_user_name", "import get_user_name"), ("tiny/audit.py", "= fetch_user_name(", "= get_user_name(")]),
]

# ---- non-editing: T09 classify, T10 summarise ----
TIER_RULES = """You triage backlog cards for a software team. For each card give a recommended model tier and a badge.
tier: "local" = short and mechanical, one place to change, a command can check it, no judgement; "capable" = clear spec that needs some reasoning and several files; "frontier" = design, security, anything across repositories, or an Accept line that needs judgement.
badge: "no-regret" = clearly worth doing whatever else happens; "big-ticket" = large investment; "fork" = a choice that sends the work one way or another; "bug" = something is broken.
Reply with ONE JSON object and nothing else, in this shape: {"cards": [{"n": 1, "tier": "...", "badge": "..."}, {"n": 2, "tier": "...", "badge": "..."}]} with one entry per card."""

CARDS = [
    ("Change DEFAULT_TIMEOUT from 30 to 60 in config.py line 4. Accept: tests/test_t01.py passes.", "local", "no-regret"),
    ("The function parse_date() in dates.py raises IndexError when given an empty string; it should return None. Failing test attached. Accept: the test passes.", "local", "bug"),
    ("Design the access model so that every tenant's data is isolated across the hive, the explorer and the billing service (three repositories). Accept: a design a security reviewer signs off.", "frontier", "big-ticket"),
    ("We can store attachments either in the database or on disk, and each choice changes the public API and the backup story. Decide which, then the API work follows.", "frontier", "fork"),
]

NONEDIT = [
    {"id": "T09", "kind": "classify", "editing": False, "title": "Classify four cards into tier and badge",
     "system": TIER_RULES,
     "prompt": "\n\n".join(f"Card {i}: {c[0]}" for i, c in enumerate(CARDS, 1)), "json": True},
    {"id": "T10", "kind": "summarise", "editing": False, "title": "Summarise a 200-line failing log into 3 lines quoting the error",
     "system": "You read CI logs. Summarise the log in exactly 3 lines of plain text (no bullets, no markdown). One of the lines must quote the root-cause error line from the log exactly as it is written there, and one must name the failing test.",
     "prompt": None, "json": False},
]


def make_log() -> str:
    """A 200-line log with one real failure in the middle and distractors that look scary but are not the cause."""
    rnd = random.Random(7)
    lines = []
    mods = ["sync.worker", "sync.queue", "http.client", "db.pool", "cache"]
    for i in range(200):
        ts = f"2026-12-13T02:{i // 60:02d}:{i % 60:02d}Z"
        lines.append(f"{ts} INFO  {rnd.choice(mods)} request {rnd.randint(1000, 9999)} ok in {rnd.randint(3, 90)}ms")
    lines[41] = "2026-12-13T02:00:41Z WARN  http.client ConnectionResetError: retrying (attempt 2 of 3), succeeded"
    lines[77] = "2026-12-13T02:01:17Z WARN  cache DeprecationWarning: get_many() is deprecated"
    lines[118] = "2026-12-13T02:01:58Z ERROR db.pool timeout acquiring connection, retried and recovered"
    tb = ["=================================== FAILURES ===================================",
          "___________________________ test_push_batch ____________________________",
          "tests/test_sync.py:58: in test_push_batch",
          "    result = worker.push(batch)",
          "sync/worker.py:112: in push",
          "    tenant = row['tenant_id']",
          "E   KeyError: 'tenant_id'",
          "=========================== short test summary info ============================",
          "FAILED tests/test_sync.py::test_push_batch - KeyError: 'tenant_id'",
          "======================= 1 failed, 36 passed in 41.20s ========================"]
    lines[150:150 + len(tb)] = tb
    lines = lines[:200]
    return "\n".join(lines)


def check_classify(text: str) -> tuple[bool, str]:
    try:
        data = json.loads(text)
        if isinstance(data, dict):  # some models wrap the array
            data = next((v for v in data.values() if isinstance(v, list)), data)
        got = {int(d["n"]): (str(d["tier"]).lower(), str(d["badge"]).lower()) for d in data}
    except Exception as e:  # noqa: BLE001
        return False, f"not the requested JSON ({type(e).__name__})"
    wrong = []
    for i, (_, tier, badge) in enumerate(CARDS, 1):
        g = got.get(i, ("?", "?"))
        if g != (tier, badge):
            wrong.append(f"card {i}: got {g[0]}/{g[1]}, wanted {tier}/{badge}")
    right = 4 - len(wrong)
    return (not wrong), (f"{right}/4 cards right" + ("" if not wrong else "; " + "; ".join(wrong)))


def check_summary(text: str) -> tuple[bool, str]:
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    problems = []
    if len(lines) != 3:
        problems.append(f"{len(lines)} lines, wanted 3")
    if "KeyError: 'tenant_id'" not in text:
        problems.append("does not quote KeyError: 'tenant_id'")
    if "test_push_batch" not in text:
        problems.append("does not name test_push_batch")
    if "ConnectionResetError" in text or "DeprecationWarning" in text:
        problems.append("blames a distractor")
    return (not problems), ("ok" if not problems else "; ".join(problems))


TASKS = EDITING + NONEDIT
