"""
total_recall/sandbox.py — Dream Sandbox + REM (Rapid Engineering Mode)
==========================================================================

Architecture
------------
The dreaming agent operates as a **proposer, not an executor**.  Every change
it makes during autonomous execution is isolated in a dedicated Git branch
(``dream/YYYYMMDD-HHmm``).  Nothing touches ``main`` or any active branch
without explicit human approval.

There are two execution modes:

``run(tasks)`` — **Passive Dream mode**.  Execute an explicit list of tasks
(or auto-pull from the backlog) inside a sand-boxed branch.  Tests gate the
branch; failure deletes it and requeues tasks.

``run_rem(tasks, rounds)`` — **REM (Rapid Engineering Mode)**.  Iterative
execution with up to ``rounds`` self-correction cycles per task.  When tests
fail, the LLM receives the failure log and tries again before the branch is
abandoned.  Additionally, ``run_rem`` can self-generate tasks from memory when
no backlog is provided.

Safety constraints (hard):

1. **Git isolation** — all file writes go to a fresh branch; ``main``/``master``
   are never touched.
2. **File scope** — the agent may only modify files that are already indexed in
   the MemoryStore.  Untracked files, lock files, CI configs, and secrets are
   off-limits.
3. **Test gate** — before the branch is kept, ``pytest --tb=short`` must exit 0.
   In REM mode the LLM gets up to ``repair_rounds`` attempts to fix failures.
4. **Token budget** — each session caps LLM calls at ``max_tokens`` (default
   50,000 for passive, 100,000 for REM).  When the budget is exhausted the
   session ends gracefully.
5. **Rate limit** — at most one dream session per hour (bypassed with ``force=True``).
6. **No destructive ops** — ``git push``, ``git merge``, ``git force-push``,
   and ``rm -rf`` are not permitted.

Security model
--------------
The six constraints above are **Python-level guardrails**, not OS-level
sandboxing.  They are designed to prevent *accidental* damage by a
well-intentioned LLM, not to stop a malicious or compromised model.

**What the constraints protect against:**

* Accidental writes to main / production branches.
* Tests that regress being merged without human sign-off.
* Unbounded LLM API spend (token budget cap).
* Rapid-fire dream loops thrashing the repo (rate limit).

**What they do NOT protect against:**

* A compromised LLM writing arbitrary Python that executes during tests.
* Side-effects of LLM-generated code (network calls, file reads outside repo).
* ``force=True`` bypassing rate limits and approval gates (intentional escape hatch).

**To harden beyond Python guardrails** (recommended for automated/unattended use):

1. Run the dream process inside a container with the repo bind-mounted read-only
   everywhere except ``/tmp``::

       docker run --rm -v /path/to/repo:/repo:ro -v /tmp/dream:/tmp \
           total-recall-sandbox python -m total_recall dream --once

2. Or use Linux namespaces (``unshare --user --pid --net --mount``) to restrict
   network access and process visibility.

3. Set ``TOTAL_RECALL_DREAM_ALLOW_LIST`` (comma-separated glob patterns) to
   restrict which files the dream agent may write.  When set, any write outside
   the allow list raises ``DreamPermissionError`` before the file is touched.

These hardening options are not required for normal use — the Python guardrails
are sufficient for local, single-developer workflows where the user reviews
every branch before merging.

Approval workflow::

    # On wake-up:
    python -m total_recall morning-report

    # Review the branch:
    git diff main..dream/20260528-0300

    # Accept or discard:
    python -m total_recall approve dream/20260528-0300
    python -m total_recall reject  dream/20260528-0300

    # Or in the Memory Explorer (browser):
    # Open http://127.0.0.1:7331  →  DREAM LOG tab  →  Approve / Reject

Public API
----------
    sandbox = DreamSandbox(repo_root="/path/to/repo", store=my_store)
    report  = sandbox.run(tasks)                    # passive dream mode
    report  = sandbox.run_rem(tasks, rounds=3)      # REM mode with repair loops
    report  = sandbox.run_rem([], generate=True)    # self-generate tasks from memory

    # Convenience: schedule autonomous REM during system idle
    scheduler = DreamScheduler(sandbox, idle_minutes=15)
    scheduler.start()   # non-blocking daemon thread
    scheduler.stop()

    # Check whether autonomous execution is safe to attempt:
    DreamSandbox.is_git_repo(path)         # bool
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger(__name__)


# ── Exceptions ────────────────────────────────────────────────────────────────

class DreamPermissionError(PermissionError):
    """Raised when the dream agent attempts to write a file outside the
    TOTAL_RECALL_DREAM_ALLOW_LIST pattern.  Set the env var to a
    comma-separated list of glob patterns relative to the repo root.
    Example: ``TOTAL_RECALL_DREAM_ALLOW_LIST=src/**,tests/**``
    """


# ── Constants ─────────────────────────────────────────────────────────────────

_RATE_LIMIT_SECS:   int = 3_600          # one dream session per hour
_DEFAULT_MAX_TOKENS:int = 50_000
_REM_MAX_TOKENS:    int = 100_000        # REM mode gets double the budget
_BRANCH_PREFIX:     str = "dream/"
_REM_BRANCH_PREFIX: str = "rem/"        # Rapid Engineering Mode branches

# Candidate filenames searched for project vision/philosophy.
_VISION_CANDIDATES: list[str] = [
    "vision.md", "VISION.md", "AGENTS.md", "agents.md",
    "docs/vision.md", "docs/VISION.md",
]

# Files the dreaming agent is never allowed to touch, regardless of memory index.
_PROTECTED_PATTERNS: list[str] = [
    r".*\.lock$",          # Pipfile.lock, poetry.lock …
    r".*-lock\.json$",     # package-lock.json, yarn-lock.json
    r".*\.pem$",           # TLS certs
    r".*\.key$",           # private keys
    r".*\.env$",           # dotenv secrets
    r"\.github/.*",        # CI/CD configs
    r".*secrets.*",        # anything named "secrets"
    r"pyproject\.toml$",   # dependency declarations need human review
    r"setup\.cfg$",
    r"requirements.*\.txt$",
]
_PROTECTED_RE = re.compile("|".join(_PROTECTED_PATTERNS), re.IGNORECASE)


def _check_allow_list(rel_path: str) -> None:
    """
    Enforce ``TOTAL_RECALL_DREAM_ALLOW_LIST`` if set.

    The env var is a comma-separated list of fnmatch patterns relative to the
    repo root, e.g. ``src/**,tests/**``.  When set, any write whose relative
    path does not match at least one pattern raises ``DreamPermissionError``.
    """
    raw = os.environ.get("TOTAL_RECALL_DREAM_ALLOW_LIST", "").strip()
    if not raw:
        return
    import fnmatch
    patterns = [p.strip() for p in raw.split(",") if p.strip()]
    if not any(fnmatch.fnmatch(rel_path, pat) for pat in patterns):
        raise DreamPermissionError(
            f"Dream agent attempted to write {rel_path!r} which is outside "
            f"the TOTAL_RECALL_DREAM_ALLOW_LIST ({raw!r}). "
            f"Update the env var or remove it to allow all writes."
        )


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class REMConfig:
    """
    Configuration for a Rapid Engineering Mode session.

    Attributes
    ----------
    repair_rounds:
        Max LLM self-correction iterations per task when tests fail.
        After each failure the LLM receives the pytest output and may
        propose new patches.  Default: 3.
    generate_tasks:
        If True and no tasks are provided, mine the memory store for
        improvement opportunities (TODO comments, failing patterns,
        technical-debt tags).  Default: False.
    generation_k:
        Number of memory candidates to inspect during task generation.
        Default: 30.
    journal_progress:
        Write interim progress entries to semantic memory so long-running
        REM sessions are recoverable after context resets.  Default: True.
    branch_prefix:
        Prefix for REM branches.  Default: ``"rem/"``.
    """
    repair_rounds:  int  = 3
    generate_tasks: bool = False
    generation_k:   int  = 30
    journal_progress: bool = True
    branch_prefix:  str  = _REM_BRANCH_PREFIX


@dataclass
class DreamTask:
    """
    A single autonomous task spec.

    Attributes
    ----------
    title:        Short human-readable label stored in the morning report.
    description:  Full task description passed to the LLM.
    target_files: Specific files the task is expected to touch.  If empty
                  the agent may propose files itself (still subject to scope
                  constraints).
    priority:     Lower is higher priority.  Tasks are sorted ascending.
    source:       How the task was created: ``"backlog"``, ``"generated"``,
                  or ``"explicit"``.
    """
    title:        str
    description:  str
    target_files: list[str] = field(default_factory=list)
    priority:     int       = 10
    source:       str       = "explicit"   # backlog | generated | explicit


@dataclass
class TaskOutcome:
    task:          DreamTask
    success:       bool
    files_changed: list[str] = field(default_factory=list)
    tokens_used:   int       = 0
    error:         str       = ""
    diff_summary:  str       = ""
    repair_rounds: int       = 0     # how many self-correction rounds were needed


@dataclass
class DreamReport:
    """
    Full record of one dream / REM session.  Stored as a semantic memory so
    it appears in ``morning-report`` and the Memory Explorer Dream Log tab.
    """
    branch:        str
    started_at:    str              # ISO-8601 UTC
    ended_at:      str              # ISO-8601 UTC
    tasks_planned: int
    tasks_done:    int
    tests_passed:  bool
    branch_kept:   bool             # False if tests failed → branch deleted
    mode:          str              = "dream"   # "dream" | "rem"
    outcomes:      list[TaskOutcome] = field(default_factory=list)
    memory_stats:  dict[str, int]    = field(default_factory=dict)
    notes:         str               = ""

    def to_memory_text(self) -> str:
        lines = [
            f"[{self.mode}-report {self.started_at}]",
            f"branch={self.branch}  tasks={self.tasks_done}/{self.tasks_planned}",
            f"tests_passed={self.tests_passed}  branch_kept={self.branch_kept}",
        ]
        for oc in self.outcomes:
            status = "✓" if oc.success else "✗"
            repairs = f" (repaired in {oc.repair_rounds} rounds)" if oc.repair_rounds else ""
            lines.append(f"  {status} {oc.task.title}  files={oc.files_changed}{repairs}")
        if self.notes:
            lines.append(f"notes: {self.notes}")
        return "\n".join(lines)


# ── VisionAligner ─────────────────────────────────────────────────────────────

class VisionAligner:
    """
    Autonomous Product Manager: checks if a backlog task aligns with the
    project vision before execution begins.

    Reads the first ``vision_candidates`` file found in ``repo_root`` and
    calls a cheap LLM (default: claude-haiku-4-5) to decide YES/NO and,
    on YES, write a strict implementation brief.

    If no vision file is found the aligner skips the check and returns a
    generic brief so execution always proceeds.

    Parameters
    ----------
    repo_root :
        Path to the repository root.
    api_key :
        Anthropic API key.  May be None; if so, alignment always passes.
    model :
        Claude model to use for alignment (a cheap/fast model is sufficient).
    """

    def __init__(
        self,
        repo_root: str | Path,
        api_key:   str | None = None,
        model:     str        = "claude-haiku-4-5",
        store      = None,         # optional MemoryStore for vision + intent lookups
    ) -> None:
        self.repo_root = Path(repo_root)
        self.api_key   = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.model     = model
        self.store     = store
        self._vision:  str | None = None   # cached vision text
        self._latent_intent: str | None = None  # cached latent intent profile

    # ── Public ────────────────────────────────────────────────────────────────

    def align(self, task_title: str, task_description: str) -> str | None:
        """Check alignment and return an implementation brief.

        Returns
        -------
        str
            Implementation brief (non-empty string) when the task ALIGNS.
        None
            When the task is REJECTED as misaligned with the vision.

        If no API key or no vision file is available, always returns a brief
        (graceful degradation so the sandbox can still run).
        """
        vision = self._load_vision()
        if not self.api_key or not vision:
            # No alignment check possible — generate a generic brief.
            return self._generic_brief(task_title, task_description)

        try:
            import anthropic as _ant
        except ImportError:
            return self._generic_brief(task_title, task_description)

        latent_intent = self._load_latent_intent()
        intent_section = (
            f"\nLATENT INTENT (behavioral — what this developer actually prioritizes now)\n"
            f"{'─'*60}\n{latent_intent[:800]}\n\n"
            "If the vision and latent intent conflict, weight the latent intent more "
            "heavily — it reflects current phase, not aspirational direction.\n"
        ) if latent_intent else ""

        prompt = (
            "You are the autonomous product manager for this project.\n"
            "Your job: decide whether the backlog task below aligns with the "
            "project vision, then (if yes) write a strict implementation brief.\n\n"
            f"PROJECT VISION\n{'─'*60}\n{vision[:2500]}\n"
            f"{intent_section}\n"
            f"BACKLOG TASK\n{'─'*60}\n"
            f"Title: {task_title}\n"
            f"Description:\n{task_description or '(none)'}\n\n"
            "Respond with EXACTLY this format (no extra text):\n"
            "ALIGNED: YES   or   ALIGNED: NO\n"
            "REASON: <one sentence>\n"
            "BRIEF: <if YES: 3-5 sentence implementation brief; "
            "if NO: leave blank>"
        )
        try:
            client = _ant.Anthropic(api_key=self.api_key)
            resp = client.messages.create(
                model=self.model,
                max_tokens=400,
                messages=[{"role": "user", "content": prompt}],
            )
            text = resp.content[0].text if resp.content else ""
        except Exception as exc:
            log.warning("VisionAligner: LLM call failed (%s) — proceeding", exc)
            return self._generic_brief(task_title, task_description)

        if "ALIGNED: YES" in text:
            m = re.search(r"BRIEF:\s*(.*?)(?:\Z)", text, re.DOTALL | re.IGNORECASE)
            brief = m.group(1).strip() if m else ""
            return brief or self._generic_brief(task_title, task_description)
        else:
            reason_m = re.search(r"REASON:\s*(.+)", text)
            reason = reason_m.group(1).strip() if reason_m else "misaligned with vision"
            log.info("VisionAligner: REJECTED task %r — %s", task_title, reason)
            return None   # signals rejection

    def rejection_reason(self, task_title: str, task_description: str) -> str:
        """Return the rejection reason string (for logging). Lightweight re-call."""
        vision = self._load_vision()
        if not self.api_key or not vision:
            return "no vision file"
        try:
            import anthropic as _ant
            client = _ant.Anthropic(api_key=self.api_key)
            prompt = (
                f"Vision excerpt:\n{vision[:800]}\n\n"
                f"Task: {task_title}\n{task_description or ''}\n\n"
                "One sentence: why is this task misaligned with the vision?"
            )
            resp = client.messages.create(
                model=self.model,
                max_tokens=80,
                messages=[{"role": "user", "content": prompt}],
            )
            return (resp.content[0].text or "").strip()
        except Exception:
            return "misaligned with vision"

    # ── Private ───────────────────────────────────────────────────────────────

    def _load_vision(self) -> str | None:
        if self._vision is not None:
            return self._vision or None
        # Try file candidates first
        for candidate in _VISION_CANDIDATES:
            path = self.repo_root / candidate
            if path.is_file():
                self._vision = path.read_text(encoding="utf-8", errors="replace")[:4000]
                log.info("VisionAligner: using vision file %s", path)
                return self._vision
        # Fall back to memory store __vision__ tag
        if self.store is not None:
            try:
                rows = self.store._conn.execute(
                    "SELECT text FROM memories WHERE tier='semantic' "
                    "AND json_extract(metadata_json,'$.\"__tag__\"')='__vision__' "
                    "ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
                if rows:
                    self._vision = rows[0][:4000]
                    log.info("VisionAligner: using vision from memory store")
                    return self._vision
            except Exception as exc:
                log.debug("VisionAligner: store vision lookup failed (%s)", exc)
        self._vision = ""   # no file, use empty sentinel
        return None

    def _load_latent_intent(self) -> str | None:
        """Load the most recent __latent_intent__ memory from the store."""
        if self._latent_intent is not None:
            return self._latent_intent or None
        if self.store is None:
            return None
        try:
            row = self.store._conn.execute(
                "SELECT text FROM memories WHERE tier='semantic' "
                "AND json_extract(metadata_json,'$.\"__tag__\"')='__latent_intent__' "
                "ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if row:
                self._latent_intent = row[0][:2000]
                return self._latent_intent
        except Exception as exc:
            log.debug("VisionAligner: latent intent lookup failed (%s)", exc)
        self._latent_intent = ""
        return None

    @staticmethod
    def _generic_brief(title: str, description: str) -> str:
        if description:
            return f"Implement: {title}\n\n{description}"
        return f"Implement: {title}"


# ── LatentIntentSynthesizer ───────────────────────────────────────────────────

class LatentIntentSynthesizer:
    """
    Reads behavioral signals from the MemoryStore's SQLite tables and
    synthesizes a ``__latent_intent__`` memory — a compact behavioral
    fingerprint that captures what the developer *actually* prioritizes
    based on their interaction history, not just the written vision.

    Signal sources (all already exist in the store schema):
    - access_log       → memory heat map (what gets retrieved constantly)
    - file_access_log  → which files are truly in focus
    - dream_results    → approval/rejection history with reasons
    - __prompt_synthesis__ memories → recurring prompt themes
    - memories.pinned  → explicit "this matters forever" flag
    - tasks (rejected) → anti-pattern backlog

    Updated by the dream engine every 20 cycles via ``synthesize()``.
    """

    def synthesize(
        self,
        store,
        llm_fn,         # Callable[[str], str]
        dry_run: bool = False,
    ) -> str:
        """
        Read all behavioral signals, call ``llm_fn`` to synthesize a profile,
        write it to the semantic tier as ``__latent_intent__``, and return
        the profile text.
        """
        import time as _t
        signals = self._gather_signals(store)
        prompt  = self._synthesis_prompt(signals)
        try:
            profile = llm_fn(prompt)
        except Exception as exc:
            log.warning("LatentIntentSynthesizer: LLM call failed (%s)", exc)
            profile = self._fallback_profile(signals)

        if not dry_run and profile.strip():
            try:
                store.store(
                    f"[Latent Intent Profile]\n{profile}",
                    tier="semantic",
                    metadata={
                        "__tag__":         "__latent_intent__",
                        "__generated_at__": _t.time(),
                        "__signal_counts__": signals["counts"],
                    },
                )
            except Exception as exc:
                log.warning("LatentIntentSynthesizer: store write failed (%s)", exc)

        return profile

    # ── Signal gathering ──────────────────────────────────────────────────────

    def _gather_signals(self, store) -> dict:
        """Read all behavioral signal tables and return structured data."""
        conn = store._conn

        # 1. Top-accessed memories (access heat)
        hot_rows = conn.execute(
            "SELECT text, access_count FROM memories "
            "ORDER BY access_count DESC LIMIT 12"
        ).fetchall()

        # 2. Dream approval/rejection history
        try:
            dream_rows = conn.execute(
                "SELECT task_title, brief, rejection_reason, aligned "
                "FROM dream_results ORDER BY started_at DESC LIMIT 30"
            ).fetchall()
        except Exception:
            dream_rows = []

        # 3. Prompt synthesis clusters
        prompt_rows = conn.execute(
            "SELECT text FROM memories WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__prompt_synthesis__' "
            "ORDER BY created_at DESC LIMIT 6"
        ).fetchall()

        # 4. Pinned memories
        pinned_rows = conn.execute(
            "SELECT text FROM memories "
            "WHERE json_extract(metadata_json,'$.pinned')=1 LIMIT 12"
        ).fetchall()

        # 5. Rejected tasks with reasons
        try:
            rejected_task_rows = conn.execute(
                "SELECT title, json_extract(metadata_json,'$.rejection_reason') "
                "FROM tasks WHERE status='rejected' ORDER BY updated_at DESC LIMIT 10"
            ).fetchall()
        except Exception:
            rejected_task_rows = []

        # 6. File access heat
        try:
            file_rows = conn.execute(
                "SELECT path, COUNT(*) AS cnt FROM file_access_log "
                "GROUP BY path ORDER BY cnt DESC LIMIT 10"
            ).fetchall()
        except Exception:
            file_rows = []

        approvals   = [(r[0], r[1]) for r in dream_rows if r[3] == 1]
        rejections  = [(r[0], r[2]) for r in dream_rows if r[3] == 0]

        return {
            "hot_memories":    [(r[0][:200], r[1]) for r in hot_rows],
            "approvals":       approvals,
            "rejections":      rejections,
            "prompt_clusters": [r[0][:400] for r in prompt_rows],
            "pinned":          [r[0][:200] for r in pinned_rows],
            "rejected_tasks":  [(r[0], r[1]) for r in rejected_task_rows],
            "hot_files":       [(r[0], r[1]) for r in file_rows],
            "counts": {
                "hot_memories":    len(hot_rows),
                "approvals":       len(approvals),
                "rejections":      len(rejections),
                "prompt_clusters": len(prompt_rows),
                "pinned":          len(pinned_rows),
                "rejected_tasks":  len(rejected_task_rows),
                "hot_files":       len(file_rows),
            },
        }

    def _synthesis_prompt(self, signals: dict) -> str:
        sections: list[str] = []

        if signals["hot_memories"]:
            sections.append("MOST-ACCESSED MEMORIES (frequency → implicit priority):")
            for text, count in signals["hot_memories"][:7]:
                first_line = text.split("\n")[0][:160]
                sections.append(f"  [{count}×] {first_line}")

        if signals["approvals"]:
            sections.append("\nDREAM ENGINE APPROVALS (positive signal):")
            for title, brief in signals["approvals"][:6]:
                sections.append(f"  ✓ {title}  — {(brief or '').split(chr(10))[0][:120]}")

        if signals["rejections"]:
            sections.append("\nDREAM ENGINE REJECTIONS (anti-patterns to avoid):")
            for title, reason in signals["rejections"][:6]:
                sections.append(f"  ✗ {title}  — {(reason or 'no reason given')[:120]}")

        if signals["prompt_clusters"]:
            sections.append("\nRECURRING PROMPT THEMES (what the developer keeps asking):")
            for cluster in signals["prompt_clusters"][:4]:
                first_line = cluster.split("\n")[0][:200]
                sections.append(f"  → {first_line}")

        if signals["pinned"]:
            sections.append("\nPINNED MEMORIES (explicitly marked as permanently important):")
            for text in signals["pinned"][:5]:
                sections.append(f"  ★ {text.split(chr(10))[0][:160]}")

        if signals["rejected_tasks"]:
            sections.append("\nREJECTED BACKLOG TASKS (explicit direction rejections):")
            for title, reason in signals["rejected_tasks"][:5]:
                sections.append(f"  ✗ {title}: {(reason or 'no reason')[:100]}")

        if signals["hot_files"]:
            sections.append("\nFILES ACCESSED MOST (true working focus area):")
            for path, count in signals["hot_files"][:6]:
                import os as _os
                sections.append(f"  [{count}×] {_os.path.basename(path)}")

        return (
            "You are synthesizing a LATENT INTENT PROFILE for an AI-powered memory system.\n"
            "This profile captures what the developer ACTUALLY prioritizes through behavior,\n"
            "not what they wrote in a vision document.\n\n"
            "BEHAVIORAL SIGNALS:\n"
            + "\n".join(sections)
            + "\n\nBased on these signals, synthesize a concise behavioral fingerprint.\n"
            "Use EXACTLY this format:\n\n"
            "PHASE: <current dev phase, e.g. 'adoption', 'performance', 'debugging', 'shipping'>\n"
            "PRIORITY_1: <revealed priority #1> [evidence: <brief signal ref>]\n"
            "PRIORITY_2: <revealed priority #2> [evidence: <brief signal ref>]\n"
            "PRIORITY_3: <revealed priority #3> [evidence: <brief signal ref>]\n"
            "AVOID_1: <anti-pattern to avoid> [from: <rejection source>]\n"
            "AVOID_2: <anti-pattern to avoid> [from: <rejection source>]\n"
            "STEERING: <1-2 sentence directive for the dream engine's task prioritization>"
        )

    def _fallback_profile(self, signals: dict) -> str:
        """Rule-based fallback when LLM is unavailable."""
        c = signals["counts"]
        lines = [
            "PHASE: unknown (no LLM available for synthesis)",
            f"PRIORITY_1: (derived from {c['hot_memories']} accessed memories)",
            f"PRIORITY_2: (derived from {c['approvals']} dream approvals)",
            f"PRIORITY_3: (derived from {c['prompt_clusters']} prompt clusters)",
            f"AVOID_1: (derived from {c['rejections']} dream rejections)",
            f"AVOID_2: (derived from {c['rejected_tasks']} rejected tasks)",
            "STEERING: Run `total-recall intent update --ollama <model>` to generate a real profile.",
        ]
        return "\n".join(lines)


# ── ClaudeToolExecutor ────────────────────────────────────────────────────────

_TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "read_file",
        "description": "Read the full UTF-8 contents of a file (max 10 000 chars returned).",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string",
                                    "description": "Relative path from repo root"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write (or overwrite) a file.  Creates parent directories as needed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path":    {"type": "string",
                            "description": "Relative path from repo root"},
                "content": {"type": "string",
                            "description": "Full new file content"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "list_dir",
        "description": "List the immediate children of a directory.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string",
                                    "description": "Relative path from repo root (default: '.')"}},
            "required": [],
        },
    },
    {
        "name": "bash",
        "description": (
            "Run a read-only shell command (grep, find, git diff, git log, cat, ls …). "
            "Destructive operations (rm, mv, git push, git merge, git reset, "
            "pip install, apt, curl -o …) are blocked."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
    {
        "name": "done",
        "description": "Signal that implementation is complete.  Call this tool exactly once, last.",
        "input_schema": {
            "type": "object",
            "properties": {"summary": {"type": "string",
                                       "description": "Brief description of all changes made"}},
            "required": ["summary"],
        },
    },
]

# Shell commands the executor may never run (destructive or network operations).
_BASH_BLOCK_RE = re.compile(
    r"\b(rm\b|rmdir\b|mv\b|cp\b|chmod\b|chown\b|sudo\b|"
    r"git\s+push|git\s+merge|git\s+reset|git\s+checkout|git\s+branch\s+-[Dd]|"
    r"dd\b|shred\b|truncate\b|mkfs\b|"
    r"wget\b|curl\b.*-[oO]|"
    r"pip\s+install|pip3\s+install|apt\b|apt-get\b|brew\b|npm\s+install|"
    r"python\s+-m\s+pip\b|uv\s+pip\b)\b",
    re.IGNORECASE,
)


class ClaudeToolExecutor:
    """
    Implements a task using Claude's tool-use API.

    The agent receives a system prompt (including the implementation brief and
    memory context) and iteratively calls tools until it calls ``done()``, hits
    ``max_turns``, or the model sends ``end_turn``.

    All file writes are scoped to ``repo_root`` via a path-traversal guard.
    Protected patterns (lock files, secrets, CI configs …) are blocked.

    Parameters
    ----------
    repo_root : str | Path
        Working tree root.  All relative paths are resolved against this.
    api_key : str
        Anthropic API key.
    model : str
        Claude model for implementation (default: claude-sonnet-4-5 — capable
        enough for code generation while being reasonably fast).
    max_turns : int
        Hard cap on tool-call rounds before the session ends.
    """

    def __init__(
        self,
        repo_root: str | Path,
        api_key:   str,
        model:     str = "claude-sonnet-4-5",
        max_turns: int = 30,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.api_key   = api_key
        self.model     = model
        self.max_turns = max_turns

    # ── Public ────────────────────────────────────────────────────────────────

    def implement(
        self,
        system_prompt: str,
        user_message:  str,
    ) -> tuple[list[str], str]:
        """
        Run the tool-use agentic loop.

        Returns
        -------
        (files_written, summary) :
            ``files_written`` — relative paths written during this session.
            ``summary``       — the argument passed to the ``done()`` tool, or
                                an empty string if ``done()`` was never called.
        """
        try:
            import anthropic as _ant
        except ImportError as exc:
            raise RuntimeError("anthropic package not installed — pip install anthropic") from exc

        client = _ant.Anthropic(api_key=self.api_key)
        messages: list[dict] = [{"role": "user", "content": user_message}]
        files_written: list[str] = []
        summary = ""

        for turn in range(self.max_turns):
            resp = client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=system_prompt,
                tools=_TOOL_DEFINITIONS,
                messages=messages,
            )

            tool_results: list[dict] = []
            done_called = False

            for block in resp.content:
                if block.type != "tool_use":
                    continue
                result_text = self._dispatch(block.name, block.input, files_written)
                if block.name == "done":
                    summary = (block.input or {}).get("summary", "")
                    done_called = True
                tool_results.append({
                    "type":        "tool_result",
                    "tool_use_id": block.id,
                    "content":     result_text,
                })

            # Append assistant turn + tool results before looping
            messages.append({"role": "assistant", "content": resp.content})
            if tool_results:
                messages.append({"role": "user", "content": tool_results})

            if done_called or resp.stop_reason == "end_turn":
                break

        return files_written, summary

    # ── Private ───────────────────────────────────────────────────────────────

    def _dispatch(self, name: str, inputs: dict, files_written: list[str]) -> str:
        try:
            if name == "read_file":
                return self._read_file(inputs.get("path", ""))
            if name == "write_file":
                return self._write_file(
                    inputs.get("path", ""), inputs.get("content", ""), files_written
                )
            if name == "list_dir":
                return self._list_dir(inputs.get("path", "."))
            if name == "bash":
                return self._bash(inputs.get("command", ""))
            if name == "done":
                return "Implementation complete."
            return f"Unknown tool: {name}"
        except Exception as exc:
            log.warning("ClaudeToolExecutor: tool %r raised %s", name, exc)
            return f"Error: {exc}"

    def _safe_path(self, rel_path: str) -> Path | None:
        """Resolve and validate a relative path.  Returns None on traversal."""
        try:
            resolved = (self.repo_root / rel_path).resolve()
            resolved.relative_to(self.repo_root)   # raises ValueError if outside
            return resolved
        except (ValueError, OSError):
            return None

    def _read_file(self, rel_path: str) -> str:
        p = self._safe_path(rel_path)
        if p is None:
            return "Error: path traversal not allowed"
        if not p.exists():
            return f"Error: file not found: {rel_path}"
        return p.read_text(encoding="utf-8", errors="replace")[:10_000]

    def _write_file(self, rel_path: str, content: str, files_written: list[str]) -> str:
        if _PROTECTED_RE.match(rel_path):
            return f"Error: {rel_path!r} matches a protected-file pattern and cannot be modified"
        try:
            _check_allow_list(rel_path)
        except DreamPermissionError as exc:
            return f"Error: {exc}"
        p = self._safe_path(rel_path)
        if p is None:
            return "Error: path traversal not allowed"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        rel = str(p.relative_to(self.repo_root))
        if rel not in files_written:
            files_written.append(rel)
        return f"Written: {rel_path}  ({len(content)} chars)"

    def _list_dir(self, rel_path: str) -> str:
        p = self._safe_path(rel_path) or self.repo_root
        if not p.is_dir():
            return f"Error: not a directory: {rel_path}"
        entries = sorted(p.iterdir())[:60]
        return "\n".join(
            ("DIR  " if e.is_dir() else "FILE ") + e.name for e in entries
        )

    def _bash(self, command: str) -> str:
        if _BASH_BLOCK_RE.search(command):
            return "Error: command contains a blocked operation (write/network)"
        try:
            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                cwd=str(self.repo_root),
                timeout=30,
            )
            out = result.stdout[-3000:] + result.stderr[-500:]
            return out or "(no output)"
        except subprocess.TimeoutExpired:
            return "Error: command timed out (30 s)"


# ── OpenAI-compatible executor (GitHub Copilot / GitHub Models / any OAI endpoint) ──

def _anthropic_to_openai_tools(ant_tools: list[dict]) -> list[dict]:
    """Convert Anthropic tool defs to OpenAI function-calling format."""
    out = []
    for t in ant_tools:
        out.append({
            "type": "function",
            "function": {
                "name":        t["name"],
                "description": t.get("description", ""),
                "parameters":  t.get("input_schema", {"type": "object", "properties": {}}),
            },
        })
    return out


_OAI_TOOL_DEFS = _anthropic_to_openai_tools(_TOOL_DEFINITIONS)


class OpenAICompatibleExecutor:
    """
    Drop-in replacement for ``ClaudeToolExecutor`` that uses any OpenAI-
    compatible HTTP endpoint — including GitHub Copilot and GitHub Models.

    Set one of:

    1. ``GITHUB_TOKEN`` env var → talks to GitHub Models API
       (``https://models.inference.ai.azure.com``).
       Your Copilot Individual/Business/Enterprise subscription unlocks this.

    2. ``TOTAL_RECALL_LLM_API_KEY`` + ``TOTAL_RECALL_LLM_BASE_URL`` →
       generic OpenAI-compatible endpoint (self-hosted Ollama, Azure OpenAI,
       OpenRouter, etc.).

    Parameters
    ----------
    repo_root : str | Path
    api_key : str
        Bearer token for the chosen endpoint.
    base_url : str
        OpenAI-compatible base URL.
    model : str
        Model name as accepted by the endpoint.
    max_turns : int
        Hard cap on tool-call rounds.
    """

    # GitHub Models endpoint — free with Copilot subscription
    GITHUB_MODELS_URL = "https://models.inference.ai.azure.com"
    # Claude via GitHub Models — exact model ID as returned by the /models endpoint
    GITHUB_DEFAULT_MODEL = "claude-3-5-sonnet-20241022"

    def __init__(
        self,
        repo_root: str | Path,
        api_key:   str,
        base_url:  str,
        model:     str,
        max_turns: int = 30,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.api_key   = api_key
        self.base_url  = base_url
        self.model     = model
        self.max_turns = max_turns

    # Reuse the same low-level helpers from ClaudeToolExecutor via composition
    def _safe_path(self, rel: str) -> Path | None:
        try:
            p = (self.repo_root / rel).resolve()
            p.relative_to(self.repo_root)
            return p
        except (ValueError, OSError):
            return None

    def _read_file(self, rel_path: str) -> str:
        p = self._safe_path(rel_path)
        if p is None:
            return "Error: path traversal not allowed"
        if not p.exists():
            return f"Error: file not found: {rel_path}"
        return p.read_text(encoding="utf-8", errors="replace")[:10_000]

    def _write_file(self, rel_path: str, content: str, files_written: list[str]) -> str:
        if _PROTECTED_RE.match(rel_path):
            return f"Error: {rel_path!r} is protected"
        try:
            _check_allow_list(rel_path)
        except DreamPermissionError as exc:
            return f"Error: {exc}"
        p = self._safe_path(rel_path)
        if p is None:
            return "Error: path traversal not allowed"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        rel = str(p.relative_to(self.repo_root))
        if rel not in files_written:
            files_written.append(rel)
        return f"Written: {rel_path}  ({len(content)} chars)"

    def _list_dir(self, rel_path: str) -> str:
        p = self._safe_path(rel_path) or self.repo_root
        if not p.is_dir():
            return f"Error: not a directory: {rel_path}"
        entries = sorted(p.iterdir())[:60]
        return "\n".join(("DIR  " if e.is_dir() else "FILE ") + e.name for e in entries)

    def _bash(self, command: str) -> str:
        if _BASH_BLOCK_RE.search(command):
            return "Error: command contains a blocked operation"
        try:
            r = subprocess.run(command, shell=True, capture_output=True, text=True,
                               cwd=str(self.repo_root), timeout=30)
            return (r.stdout[-3000:] + r.stderr[-500:]) or "(no output)"
        except subprocess.TimeoutExpired:
            return "Error: command timed out"

    def _dispatch(self, name: str, args: dict, files_written: list[str]) -> str:
        try:
            if name == "read_file":  return self._read_file(args.get("path", ""))
            if name == "write_file": return self._write_file(args.get("path", ""), args.get("content", ""), files_written)
            if name == "list_dir":   return self._list_dir(args.get("path", "."))
            if name == "bash":       return self._bash(args.get("command", ""))
            if name == "done":       return "Implementation complete."
            return f"Unknown tool: {name}"
        except Exception as exc:
            log.warning("OpenAICompatibleExecutor: tool %r raised %s", name, exc)
            return f"Error: {exc}"

    def implement(
        self,
        system_prompt: str,
        user_message:  str,
    ) -> tuple[list[str], str]:
        """Run the tool-use loop. Returns (files_written, summary)."""
        try:
            import json as _json

            import openai as _oai
        except ImportError as exc:
            raise RuntimeError("openai package not installed — pip install openai") from exc

        client = _oai.OpenAI(api_key=self.api_key, base_url=self.base_url)
        messages: list[dict] = [
            {"role": "system",  "content": system_prompt},
            {"role": "user",    "content": user_message},
        ]
        files_written: list[str] = []
        summary = ""

        for _turn in range(self.max_turns):
            resp = client.chat.completions.create(
                model=self.model,
                tools=_OAI_TOOL_DEFS,
                tool_choice="auto",
                messages=messages,
            )
            msg = resp.choices[0].message
            messages.append(msg)          # assistant turn

            if not msg.tool_calls:
                # Model answered in prose — treat as summary / done
                summary = msg.content or ""
                break

            done_called = False
            for tc in msg.tool_calls:
                args = _json.loads(tc.function.arguments or "{}")
                result = self._dispatch(tc.function.name, args, files_written)
                if tc.function.name == "done":
                    summary = args.get("summary", "")
                    done_called = True
                messages.append({
                    "role":         "tool",
                    "tool_call_id": tc.id,
                    "content":      result,
                })

            if done_called or resp.choices[0].finish_reason == "stop":
                break

        return files_written, summary


def make_tool_executor(
    repo_root: str | Path,
    *,
    api_key:  str | None = None,
    base_url: str | None = None,
    model:    str | None = None,
) -> ClaudeToolExecutor | OpenAICompatibleExecutor:
    """
    Factory: return the right executor based on available credentials.

    Priority:
      1. explicit ``api_key`` + ``base_url`` → ``OpenAICompatibleExecutor``
      2. ``ANTHROPIC_API_KEY`` env var → ``ClaudeToolExecutor``
      3. ``GITHUB_TOKEN`` env var → ``OpenAICompatibleExecutor`` pointed at
         GitHub Models (``https://models.inference.ai.azure.com``)
      4. ``TOTAL_RECALL_LLM_API_KEY`` + ``TOTAL_RECALL_LLM_BASE_URL`` env vars
         → ``OpenAICompatibleExecutor`` with custom endpoint

    Raises ``RuntimeError`` if no credentials are found.
    """
    # 1. Explicit params
    if api_key and base_url:
        return OpenAICompatibleExecutor(
            repo_root=repo_root,
            api_key=api_key,
            base_url=base_url,
            model=model or OpenAICompatibleExecutor.GITHUB_DEFAULT_MODEL,
        )

    # 2. Anthropic key
    ant_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if ant_key:
        return ClaudeToolExecutor(
            repo_root=repo_root,
            api_key=ant_key,
            model=model or "claude-sonnet-4-5",
        )

    # 3. GitHub token → GitHub Models API
    gh_token = os.environ.get("GITHUB_TOKEN", "")
    if gh_token:
        log.info("make_tool_executor: using GitHub Models API (GITHUB_TOKEN)")
        return OpenAICompatibleExecutor(
            repo_root=repo_root,
            api_key=gh_token,
            base_url=OpenAICompatibleExecutor.GITHUB_MODELS_URL,
            model=model or OpenAICompatibleExecutor.GITHUB_DEFAULT_MODEL,
        )

    # 4. Generic OpenAI-compatible
    generic_key = os.environ.get("TOTAL_RECALL_LLM_API_KEY", "")
    generic_url = os.environ.get("TOTAL_RECALL_LLM_BASE_URL", "")
    if generic_key and generic_url:
        log.info("make_tool_executor: using generic OAI endpoint %s", generic_url)
        return OpenAICompatibleExecutor(
            repo_root=repo_root,
            api_key=generic_key,
            base_url=generic_url,
            model=model or "gpt-4o",
        )

    raise RuntimeError(
        "No LLM credentials found.  Set one of:\n"
        "  ANTHROPIC_API_KEY         — Anthropic API\n"
        "  GITHUB_TOKEN              — GitHub Copilot / GitHub Models\n"
        "  TOTAL_RECALL_LLM_API_KEY + TOTAL_RECALL_LLM_BASE_URL  — custom endpoint"
    )


# ── Sandbox ───────────────────────────────────────────────────────────────────

class DreamSandbox:
    """
    Isolated execution environment for autonomous task drafting.

    Parameters
    ----------
    repo_root:
        Path to the Git working tree.  Must be a Git repository
        (``is_git_repo(repo_root)`` must return True).
    store:
        MemoryStore used for file-scope validation and reporting.
    llm_fn:
        Callable ``(prompt: str) -> str``.  Called once per file edit.
        If *None* the sandbox runs in **dry-run** mode: it plans tasks but
        does not call the LLM or write any files.
    max_tokens:
        Hard cap on total LLM tokens consumed this session.
    test_cmd:
        Shell command run as the test gate.  Must exit 0 to keep the branch.
        Default: ``pytest --tb=short -q``.
    """

    def __init__(
        self,
        repo_root:  str | Path,
        store:      Any,                        # MemoryStore (avoids circular import)
        llm_fn:     Callable[[str], str] | None = None,
        max_tokens: int                            = _DEFAULT_MAX_TOKENS,
        test_cmd:   str                            = "pytest --tb=short -q",
    ) -> None:
        self.repo_root  = Path(repo_root).resolve()
        self.store      = store
        self.llm_fn     = llm_fn
        self.max_tokens = max_tokens
        self.test_cmd   = test_cmd

        if not self.is_git_repo(self.repo_root):
            raise ValueError(f"{self.repo_root} is not a Git repository")

        self._tokens_used:  int = 0
        self._branch:       str = ""
        self._original_ref: str = ""

    # ── Public ────────────────────────────────────────────────────────────────

    def run(self, tasks: list[DreamTask], *, force: bool = False) -> DreamReport:
        """
        Execute *tasks* inside a sandboxed Git branch.

        If *tasks* is empty and a MemoryStore with a task backlog is available,
        tasks are automatically pulled from the ``todo`` backlog queue via
        :meth:`~total_recall.store.MemoryStore.pick_next_task`.

        Steps
        -----
        1. Verify rate limit (one session per hour).
        2. Load tasks from backlog if none provided.
        3. Create ``dream/YYYYMMDD-HHmm`` branch from current HEAD.
        4. Sort tasks by priority; execute each in sequence.
        5. Run test gate.
        6. If tests pass → keep branch and mark tasks ``needs-review``.
           If not → delete branch and revert tasks to ``todo``.
        7. Write DreamReport to MemoryStore.
        8. Restore original HEAD.

        Returns the DreamReport regardless of test outcome.
        """
        self._check_rate_limit(bypass=force)

        # ── Auto-load from backlog if no tasks supplied ────────────────────────
        if not tasks:
            pulled = self._pull_backlog_tasks()
            if not pulled:
                log.info("dream sandbox: no tasks in backlog — nothing to do")
                return DreamReport(
                    branch="", started_at="", ended_at="",
                    tasks_planned=0, tasks_done=0,
                    tests_passed=True, branch_kept=False,
                    notes="No todo tasks in backlog.",
                )
            tasks = pulled
        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._branch = _BRANCH_PREFIX + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
        self._original_ref = self._git("rev-parse", "--abbrev-ref", "HEAD").strip()

        self._git("checkout", "-b", self._branch)
        log.info("dream sandbox: created branch %s", self._branch)

        outcomes: list[TaskOutcome] = []
        for task in sorted(tasks, key=lambda t: t.priority):
            if self._tokens_used >= self.max_tokens:
                log.warning("dream sandbox: token budget exhausted, stopping early")
                break
            outcome = self._execute_task(task)
            outcomes.append(outcome)

        # ── Test gate ─────────────────────────────────────────────────────────
        tests_passed = self._run_tests()
        if tests_passed:
            log.info("dream sandbox: tests passed — branch %s kept", self._branch)
            # Mark successfully executed backlog tasks as needs-review
            for outcome in outcomes:
                tid = getattr(outcome.task, "_backlog_id", None)
                if tid and outcome.success:
                    try:
                        self.store.update_task(tid, status="needs-review",
                                               branch=self._branch)
                    except Exception:
                        pass
        else:
            log.warning("dream sandbox: tests FAILED — deleting branch %s", self._branch)
            # Revert in-progress backlog tasks back to todo
            for outcome in outcomes:
                tid = getattr(outcome.task, "_backlog_id", None)
                if tid:
                    try:
                        self.store.update_task(tid, status="todo")
                    except Exception:
                        pass
            self._git("checkout", self._original_ref)
            self._git("branch", "-D", self._branch)

        ended_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        # ── Sleep-cycle memory stats ──────────────────────────────────────────
        try:
            sleep_result = self.store.sleep()
        except Exception:
            sleep_result = {}

        report = DreamReport(
            branch        = self._branch if tests_passed else f"{self._branch} (DELETED)",
            started_at    = started_at,
            ended_at      = ended_at,
            tasks_planned = len(tasks),
            tasks_done    = sum(1 for o in outcomes if o.success),
            tests_passed  = tests_passed,
            branch_kept   = tests_passed,
            mode          = "dream",
            outcomes      = outcomes,
            memory_stats  = sleep_result,
        )

        # Write per-task dream_results rows
        import time as _t
        for outcome in outcomes:
            tid = getattr(outcome.task, "_backlog_id", None) or ""
            try:
                self.store.write_dream_result(
                    task_id=tid,
                    task_title=outcome.task.title,
                    branch=self._branch if tests_passed else "",
                    status="passed" if (outcome.success and tests_passed) else "failed",
                    aligned=True,
                    iterations=0,
                    brief=outcome.task.description or "",
                    test_output="" if tests_passed else report.notes[-2000:],
                    started_at=_t.time(),
                    finished_at=_t.time(),
                )
            except Exception:
                pass

        # Restore HEAD regardless of outcome
        try:
            self._git("checkout", self._original_ref)
        except Exception:
            pass

        # Persist report to memory
        try:
            self.store.store(
                report.to_memory_text(),
                metadata={"__tag__": "__dream_report__", "branch": self._branch},
                tier="semantic",
            )
        except Exception:
            log.exception("dream sandbox: failed to write report to memory")

        return report

    @staticmethod
    def is_git_repo(path: str | Path) -> bool:
        """Return True if *path* is inside a Git working tree."""
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--git-dir"],
                cwd=str(path), capture_output=True, check=False,
            )
            return result.returncode == 0
        except FileNotFoundError:
            return False

    def run_rem(
        self,
        tasks:   list[DreamTask],
        *,
        config:  REMConfig | None = None,
        force:   bool                = False,
    ) -> DreamReport:
        """
        **Rapid Engineering Mode** — iterative autonomous execution with
        self-correction.

        Differences from :meth:`run`:

        * Up to ``config.repair_rounds`` self-correction iterations per task
          when the test gate fails.  Each iteration feeds the pytest failure
          log back to the LLM so it can patch its own mistakes.
        * ``config.generate_tasks=True`` mines the MemoryStore for tasks when
          none are provided (TODO markers, technical-debt tags).
        * Progress is journaled to semantic memory after each task so long
          sessions survive context resets (``config.journal_progress=True``).
        * Uses a larger token budget (``_REM_MAX_TOKENS = 100k`` by default).
        * Branches are prefixed ``rem/`` to distinguish them in the morning
          report.

        Parameters
        ----------
        tasks:   Explicit task list.  Pass ``[]`` to auto-generate from memory.
        config:  :class:`REMConfig` instance; defaults are used if None.
        force:   Bypass the one-session-per-hour rate limit.

        Returns
        -------
        DreamReport with ``mode="rem"``.
        """
        cfg = config or REMConfig()
        self._check_rate_limit(bypass=force)
        saved_max = self.max_tokens
        self.max_tokens = max(self.max_tokens, _REM_MAX_TOKENS)

        # ── Resolve task list ─────────────────────────────────────────────────
        if not tasks:
            if cfg.generate_tasks:
                tasks = self._generate_tasks_from_memory(k=cfg.generation_k)
            if not tasks:
                tasks = self._pull_backlog_tasks()
        if not tasks:
            log.info("rem: no tasks available — nothing to do")
            self.max_tokens = saved_max
            return DreamReport(
                branch="", started_at="", ended_at="",
                tasks_planned=0, tasks_done=0,
                tests_passed=True, branch_kept=False,
                mode="rem", notes="No tasks available for REM session.",
            )

        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._branch = cfg.branch_prefix + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
        self._original_ref = self._git("rev-parse", "--abbrev-ref", "HEAD").strip()
        self._git("checkout", "-b", self._branch)
        log.info("rem: created branch %s", self._branch)

        outcomes: list[TaskOutcome] = []
        for task in sorted(tasks, key=lambda t: t.priority):
            if self._tokens_used >= self.max_tokens:
                log.warning("rem: token budget exhausted")
                break
            outcome = self._execute_task_with_repair(task, cfg.repair_rounds)
            outcomes.append(outcome)
            if cfg.journal_progress:
                self._journal_progress(task, outcome)

        # ── Final test gate ───────────────────────────────────────────────────
        tests_passed, test_log = self._run_tests_with_output()
        if tests_passed:
            log.info("rem: final tests passed — branch %s kept", self._branch)
            for outcome in outcomes:
                tid = getattr(outcome.task, "_backlog_id", None)
                if tid and outcome.success:
                    try:
                        self.store.update_task(tid, status="needs-review",
                                               branch=self._branch)
                    except Exception:
                        pass
        else:
            log.warning("rem: final tests FAILED after all repair rounds — deleting %s",
                        self._branch)
            for outcome in outcomes:
                tid = getattr(outcome.task, "_backlog_id", None)
                if tid:
                    try:
                        self.store.update_task(tid, status="todo")
                    except Exception:
                        pass
            self._git("checkout", self._original_ref)
            self._git("branch", "-D", self._branch)

        ended_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            sleep_result = self.store.sleep()
        except Exception:
            sleep_result = {}

        report = DreamReport(
            branch        = self._branch if tests_passed else f"{self._branch} (DELETED)",
            started_at    = started_at,
            ended_at      = ended_at,
            tasks_planned = len(tasks),
            tasks_done    = sum(1 for o in outcomes if o.success),
            tests_passed  = tests_passed,
            branch_kept   = tests_passed,
            mode          = "rem",
            outcomes      = outcomes,
            memory_stats  = sleep_result,
            notes         = "" if tests_passed else f"Final test log:\n{test_log[-2000:]}",
        )

        try:
            self._git("checkout", self._original_ref)
        except Exception:
            pass

        try:
            self.store.store(
                report.to_memory_text(),
                metadata={"__tag__": "__dream_report__", "branch": self._branch,
                          "mode": "rem"},
                tier="semantic",
            )
        except Exception:
            log.exception("rem: failed to write report to memory")

        self.max_tokens = saved_max
        return report

    def run_vision_rem(
        self,
        *,
        max_tasks:        int                    = 3,
        repair_rounds:    int                    = 3,
        vision_aligner:   VisionAligner | None   = None,
        tool_executor:    ClaudeToolExecutor | None = None,
        force:            bool                   = False,
    ) -> DreamReport:
        """
        **Vision-aligned REM Engine** — the full autonomous implementation loop.

        This is the highest-capability dream mode.  For each backlog task it:

        1. **Vision PM**: calls ``vision_aligner.align()`` to check the task
           against the project philosophy.  Rejected tasks are recorded in
           ``dream_results`` and skipped.
        2. **Branch isolation**: creates ``dream/task-{short_id}`` from HEAD.
        3. **Claude tool-use implementation**: ``tool_executor.implement()``
           runs an agentic loop with read_file / write_file / bash / done tools.
        4. **Self-correction**: pytest runs after implementation.  On failure
           Claude receives the error log and may fix its own code, up to
           ``repair_rounds`` times.
        5. **Commit or discard**: passing branches are kept; failing branches
           are deleted and tasks reverted to ``todo``.
        6. **Structured results**: every task outcome is persisted to the
           ``dream_results`` table for the morning report.

        If no ``vision_aligner`` or ``tool_executor`` is supplied the method
        falls back to the text-patch ``run_rem()`` path so it degrades
        gracefully when the Anthropic API key is absent.

        Parameters
        ----------
        max_tasks :
            Maximum number of tasks to process in this session.
        repair_rounds :
            Self-correction iterations per task (matches ``REMConfig.repair_rounds``).
        vision_aligner :
            ``VisionAligner`` instance.  Created from env if not provided.
        tool_executor :
            ``ClaudeToolExecutor`` instance.  Created from env if not provided.
        force :
            Bypass the one-session-per-hour rate limit.
        """
        import time as _time

        # ── Resolve helpers from env when not injected ────────────────────────
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if vision_aligner is None and api_key:
            vision_aligner = VisionAligner(self.repo_root, api_key)
        if tool_executor is None:
            try:
                tool_executor = make_tool_executor(self.repo_root, api_key=api_key or None)
            except RuntimeError:
                tool_executor = None

        # ── Graceful degradation: fall back to text-patch REM ─────────────────
        if tool_executor is None:
            log.info("run_vision_rem: no LLM credentials — falling back to run_rem()")
            cfg = REMConfig(repair_rounds=repair_rounds, generate_tasks=False)
            return self.run_rem([], config=cfg, force=force)

        self._check_rate_limit(bypass=force)

        # ── Pull tasks from backlog ───────────────────────────────────────────
        tasks = self._pull_backlog_tasks(max_tasks=max_tasks)
        if not tasks:
            log.info("run_vision_rem: no todo tasks in backlog")
            return DreamReport(
                branch="", started_at="", ended_at="",
                tasks_planned=0, tasks_done=0,
                tests_passed=True, branch_kept=False,
                mode="vision-rem",
                notes="No todo tasks in backlog.",
            )

        started_at_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _time.time()
        outcomes: list[TaskOutcome] = []
        original_ref   = self._git("rev-parse", "--abbrev-ref", "HEAD").strip()

        for task in sorted(tasks, key=lambda t: t.priority):
            task_started = _time.time()
            task_id: str = getattr(task, "_backlog_id", "") or ""

            # ── Step 1: Vision PM alignment ───────────────────────────────────
            brief: str | None = None
            if vision_aligner is not None:
                brief = vision_aligner.align(task.title, task.description or "")
            else:
                brief = VisionAligner._generic_brief(task.title, task.description or "")

            if brief is None:
                # Task rejected by vision PM
                reason = "misaligned with vision"
                log.info("run_vision_rem: REJECTED task %r", task.title)
                if task_id:
                    try:
                        self.store.update_task(task_id, status="rejected")
                    except Exception:
                        pass
                try:
                    self.store.write_dream_result(
                        task_id=task_id,
                        task_title=task.title,
                        status="rejected",
                        aligned=False,
                        rejection_reason=reason,
                        started_at=task_started,
                        finished_at=_time.time(),
                    )
                except Exception:
                    pass
                outcomes.append(TaskOutcome(
                    task=task, success=False,
                    error=f"Rejected by VisionAligner: {reason}",
                ))
                continue

            # ── Step 2: Create isolated git branch ────────────────────────────
            short_id = (task_id or task.title)[:8].replace(" ", "-")
            branch = f"dream/task-{short_id}-{datetime.now(timezone.utc).strftime('%H%M')}"
            self._branch = branch
            self._original_ref = original_ref
            try:
                self._git("checkout", "-b", branch)
            except Exception as exc:
                log.error("run_vision_rem: failed to create branch %s: %s", branch, exc)
                outcomes.append(TaskOutcome(task=task, success=False, error=str(exc)))
                continue

            # ── Step 3: Build context + system prompt ─────────────────────────
            ctx = ""
            try:
                ctx = self.store.get_context(task.description or task.title)
            except Exception:
                pass

            system_prompt = (
                "You are an autonomous software engineer operating on a git branch.\n"
                "Implement the feature described in the user message using the tools.\n"
                "Rules:\n"
                "  • Read files before modifying them.\n"
                "  • Only modify files within the repository — never absolute paths "
                "outside the repo.\n"
                "  • Do not modify lock files, .env files, CI configs, or pyproject.toml.\n"
                "  • After all changes, call done() with a summary.\n"
                "  • Write tests alongside implementation code when practical.\n"
            )
            user_message = (
                f"IMPLEMENTATION BRIEF\n{'─'*60}\n{brief}\n\n"
                f"MEMORY CONTEXT (relevant codebase excerpts)\n{'─'*60}\n"
                f"{ctx or '(no context retrieved)'}\n\n"
                f"Implement the feature. Start by reading the relevant files, "
                f"then make the necessary changes, and finally call done()."
            )

            # ── Step 4: Claude tool-use implementation ────────────────────────
            files_written: list[str] = []
            summary       = ""
            impl_error    = ""
            try:
                files_written, summary = tool_executor.implement(
                    system_prompt, user_message
                )
                if files_written:
                    for f in files_written:
                        try:
                            self._git("add", f)
                        except Exception:
                            pass
                    self._git("commit", "-m",
                              f"[dream] {task.title}\n\n{summary or 'Autonomously drafted.'}")
            except Exception as exc:
                impl_error = str(exc)
                log.error("run_vision_rem: implementation error for task %r: %s",
                          task.title, exc)

            # ── Step 5: Self-correction loop ──────────────────────────────────
            ok      = False
            test_log = ""
            repair_count = 0

            if impl_error:
                ok = False
                test_log = impl_error
            else:
                ok, test_log = self._run_tests_with_output()

            for repair_num in range(1, repair_rounds + 1):
                if ok:
                    break
                repair_count = repair_num
                log.info("run_vision_rem: repair round %d/%d for %r",
                         repair_num, repair_rounds, task.title)

                repair_system = (
                    "You are an autonomous software engineer in REPAIR mode.\n"
                    "Your previous implementation broke tests.  "
                    "Read the failure output below, identify the root cause, "
                    "and fix the code.  Call done() when repaired.\n"
                )
                repair_msg = (
                    f"ORIGINAL BRIEF\n{brief}\n\n"
                    f"PYTEST FAILURE OUTPUT\n{'─'*60}\n"
                    f"{test_log[-3000:]}\n\n"
                    "Fix the failing tests.  Call done() when done."
                )
                try:
                    new_files, repair_summary = tool_executor.implement(
                        repair_system, repair_msg
                    )
                    files_written.extend(f for f in new_files if f not in files_written)
                    for f in new_files:
                        try:
                            self._git("add", f)
                        except Exception:
                            pass
                    if new_files:
                        self._git("commit", "-m",
                                  f"[dream-repair r{repair_num}] {task.title}")
                except Exception as exc:
                    test_log += f"\nRepair round {repair_num} error: {exc}"
                    break

                ok, test_log = self._run_tests_with_output()

            # ── Step 6: Commit or discard ─────────────────────────────────────
            if ok:
                log.info("run_vision_rem: task %r PASSED — branch %s kept", task.title, branch)
                if task_id:
                    try:
                        self.store.update_task(task_id, status="needs-review",
                                               branch=branch)
                    except Exception:
                        pass
            else:
                log.warning("run_vision_rem: task %r FAILED — discarding branch %s",
                            task.title, branch)
                if task_id:
                    try:
                        self.store.update_task(task_id, status="todo")
                    except Exception:
                        pass
                try:
                    self._git("checkout", original_ref)
                    self._git("branch", "-D", branch)
                except Exception:
                    pass

            # ── Step 7: Write structured result ───────────────────────────────
            try:
                self.store.write_dream_result(
                    task_id=task_id,
                    task_title=task.title,
                    branch=branch if ok else "",
                    status="passed" if ok else "failed",
                    aligned=True,
                    iterations=repair_count,
                    brief=brief[:2000],
                    test_output=test_log[-2000:] if not ok else "",
                    started_at=task_started,
                    finished_at=_time.time(),
                )
            except Exception:
                pass

            outcomes.append(TaskOutcome(
                task          = task,
                success       = ok,
                files_changed = files_written,
                repair_rounds = repair_count,
                diff_summary  = summary or (f"failed: {test_log[:200]}" if not ok else ""),
                error         = "" if ok else test_log[-500:],
            ))

        # ── Restore HEAD ──────────────────────────────────────────────────────
        try:
            self._git("checkout", original_ref)
        except Exception:
            pass

        ended_at_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        n_done = sum(1 for o in outcomes if o.success)

        report = DreamReport(
            branch        = "dream/task-*",
            started_at    = started_at_iso,
            ended_at      = ended_at_iso,
            tasks_planned = len(tasks),
            tasks_done    = n_done,
            tests_passed  = n_done == len(tasks),
            branch_kept   = n_done > 0,
            mode          = "vision-rem",
            outcomes      = outcomes,
        )

        # Persist report summary to memory
        try:
            self.store.store(
                report.to_memory_text(),
                metadata={"__tag__": "__dream_report__", "mode": "vision-rem"},
                tier="episodic",
            )
        except Exception:
            log.exception("run_vision_rem: failed to write report to memory")

        return report

    # ── Private ───────────────────────────────────────────────────────────────

    def _execute_task_with_repair(
        self, task: DreamTask, max_repair_rounds: int
    ) -> TaskOutcome:
        """
        Execute *task*.  If the initial attempt breaks tests, feed the failure
        log back to the LLM and let it try to repair the issue.
        """
        outcome = self._execute_task(task)
        if outcome.success and max_repair_rounds > 0:
            ok, test_log = self._run_tests_with_output()
            if not ok:
                outcome = self._repair_loop(task, outcome, test_log, max_repair_rounds)
        return outcome

    def _repair_loop(
        self,
        task:       DreamTask,
        outcome:    TaskOutcome,
        test_log:   str,
        max_rounds: int,
    ) -> TaskOutcome:
        """Iterative self-correction — shows pytest output to the LLM and re-patches."""
        if self.llm_fn is None:
            return outcome

        for round_num in range(1, max_rounds + 1):
            log.info("rem: repair round %d/%d for task %r", round_num, max_rounds, task.title)
            prompt = self._build_repair_prompt(task, test_log)
            try:
                response = self.llm_fn(prompt)
            except Exception as exc:
                return TaskOutcome(task=task, success=False,
                                   error=f"LLM error on repair round {round_num}: {exc}",
                                   repair_rounds=round_num)

            self._tokens_used += len(prompt) // 4 + len(response) // 4
            patches = _parse_patches(response)
            if not patches:
                continue

            allowed = self._indexed_files()
            changed: list[str] = []
            for rel_path, new_content in patches.items():
                if not self._is_allowed_file(rel_path, allowed):
                    continue
                abs_path = self.repo_root / rel_path
                abs_path.parent.mkdir(parents=True, exist_ok=True)
                abs_path.write_text(new_content, encoding="utf-8")
                changed.append(rel_path)
                self._git("add", rel_path)

            if changed:
                self._git("commit", "-m",
                          f"[rem-repair r{round_num}] {task.title}")

            ok, test_log = self._run_tests_with_output()
            if ok:
                log.info("rem: repair succeeded on round %d", round_num)
                return TaskOutcome(
                    task          = task,
                    success       = True,
                    files_changed = list(set(outcome.files_changed + changed)),
                    tokens_used   = outcome.tokens_used + self._tokens_used,
                    repair_rounds = round_num,
                    diff_summary  = f"repaired in {round_num} round(s): {', '.join(changed)}",
                )

        return TaskOutcome(
            task=task, success=False,
            error=f"Tests still failing after {max_rounds} repair rounds.\n{test_log[-1000:]}",
            repair_rounds=max_rounds,
        )

    def _generate_tasks_from_memory(self, k: int = 30) -> list[DreamTask]:
        """
        Mine the memory store for potential engineering tasks.

        Searches for TODO/FIXME markers, known issues, and performance hints.
        Uses the LLM to convert retrieved snippets into structured task specs.
        Falls back to simple marker detection when no LLM is available.
        Returns at most 5 generated tasks.
        """
        tasks: list[DreamTask] = []
        queries = [
            "TODO FIXME HACK technical debt refactor",
            "bug error exception crash failing test",
            "known issue limitation not yet implemented",
            "performance slow latency bottleneck",
        ]
        seen_ids: set = set()
        candidates = []
        for q in queries:
            try:
                results = self.store.search(q, k=k // len(queries) + 2)
                for r in results:
                    tid = r.get("id", "")
                    if tid not in seen_ids:
                        seen_ids.add(tid)
                        candidates.append(r)
            except Exception:
                pass

        if not candidates:
            return tasks

        candidates.sort(key=lambda r: r.get("score", 0), reverse=True)
        top = candidates[:10]

        if self.llm_fn is not None:
            snippets = "\n\n".join(
                f"[{i+1}] {r.get('text','')[:300]}" for i, r in enumerate(top)
            )
            prompt = (
                "You are an autonomous engineering agent reviewing a codebase memory index.\n"
                "Below are code snippets containing TODOs, known issues, or improvement "
                "opportunities.\n\n"
                "For each distinct engineering task you identify, output exactly one block:\n\n"
                "TASK: <short title>\n"
                "DESCRIPTION: <1–3 sentences: what to implement or fix>\n"
                "PRIORITY: <integer 1–20, lower is higher priority>\n"
                "FILES: <comma-separated relative paths if known, else UNKNOWN>\n\n"
                f"Snippets:\n{snippets}\n\nOutput up to 5 TASK blocks."
            )
            try:
                response = self.llm_fn(prompt)
                self._tokens_used += len(prompt) // 4 + len(response) // 4
                tasks = _parse_generated_tasks(response)
                for t in tasks:
                    t.source = "generated"
            except Exception as exc:
                log.warning("rem: task generation LLM call failed: %s", exc)

        if not tasks:
            # Fallback: create one task per top-scoring candidate with a TODO marker
            for r in top[:3]:
                text = r.get("text", "")
                if any(m in text for m in ("TODO", "FIXME", "HACK")):
                    src = r.get("metadata", {}).get("file", "")
                    tasks.append(DreamTask(
                        title        = f"Address TODO in {Path(src).name or 'codebase'}",
                        description  = text[:400],
                        target_files = [src] if src else [],
                        priority     = 15,
                        source       = "generated",
                    ))

        return tasks[:5]

    def _journal_progress(self, task: DreamTask, outcome: TaskOutcome) -> None:
        """Write an interim progress entry to semantic memory (best-effort)."""
        try:
            status = "completed" if outcome.success else "failed"
            text = (
                f"[rem-progress {datetime.now(timezone.utc).isoformat(timespec='seconds')}] "
                f"task={task.title!r}  status={status}  "
                f"branch={self._branch}  files={outcome.files_changed}"
            )
            if outcome.error:
                text += f"\nerror: {outcome.error[:200]}"
            self.store.store(
                text,
                metadata={"__tag__": "__rem_progress__", "branch": self._branch},
                tier="semantic",
            )
        except Exception:
            pass

    def _pull_backlog_tasks(self, max_tasks: int = 3) -> list[DreamTask]:
        """Pull up to *max_tasks* ``todo`` tasks from the MemoryStore backlog."""
        pulled: list[DreamTask] = []
        for _ in range(max_tasks):
            try:
                row = self.store.pick_next_task()
            except Exception:
                break
            if row is None:
                break
            task = DreamTask(
                title        = row["title"],
                description  = row["description"],
                target_files = row.get("metadata", {}).get("target_files", []),
                priority     = row["priority"],
            )
            # Attach the DB row ID so we can update status after execution
            task._backlog_id = row["id"]  # type: ignore[attr-defined]
            pulled.append(task)
        return pulled

    def _execute_task(self, task: DreamTask) -> TaskOutcome:
        """Run one task.  Returns TaskOutcome whether it succeeded or not."""
        log.info("dream sandbox: executing task %r", task.title)

        # Validate file scope
        allowed = self._indexed_files()
        targets = task.target_files or []
        for f in targets:
            if not self._is_allowed_file(f, allowed):
                return TaskOutcome(
                    task=task, success=False,
                    error=f"file {f!r} is not in the memory index or is protected",
                )

        if self.llm_fn is None:
            # Dry-run mode: plan only
            return TaskOutcome(
                task=task, success=True,
                diff_summary="[dry-run: no LLM calls made]",
            )

        # Build the prompt
        prompt = self._build_prompt(task)
        try:
            response = self.llm_fn(prompt)
        except Exception as exc:
            return TaskOutcome(task=task, success=False, error=str(exc))

        # Parse file patches from response
        patches = _parse_patches(response)
        if not patches:
            return TaskOutcome(
                task=task, success=False,
                error="LLM response contained no parseable file patches",
            )

        # Apply patches
        changed: list[str] = []
        for rel_path, new_content in patches.items():
            abs_path = self.repo_root / rel_path
            if not self._is_allowed_file(rel_path, allowed):
                log.warning("dream sandbox: LLM proposed %r — skipped (not in scope)", rel_path)
                continue
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            abs_path.write_text(new_content, encoding="utf-8")
            changed.append(rel_path)
            self._git("add", rel_path)

        if changed:
            self._git("commit", "-m",
                      f"[dream] {task.title}\n\nAutonomously drafted. Awaiting review.")
        else:
            return TaskOutcome(task=task, success=False, error="no valid patches applied")

        # Rough token estimate: 4 chars ≈ 1 token
        self._tokens_used += len(prompt) // 4 + len(response) // 4

        return TaskOutcome(
            task          = task,
            success       = True,
            files_changed = changed,
            tokens_used   = len(prompt) // 4 + len(response) // 4,
            diff_summary  = f"modified: {', '.join(changed)}",
        )

    def _build_prompt(self, task: DreamTask) -> str:
        context = ""
        try:
            context = self.store.get_context(task.description)
        except Exception:
            pass

        return (
            f"You are an autonomous coding agent working on a Git branch.\n"
            f"You must ONLY propose changes to existing files that are explicitly "
            f"listed in the target files.\n\n"
            f"Task: {task.title}\n\n"
            f"Description:\n{task.description}\n\n"
            f"Memory context:\n{context}\n\n"
            f"Return ONLY valid unified diffs or file patches in the format:\n"
            f"<<<FILE: path/to/file.py>>>\n"
            f"<full new file content>\n"
            f"<<<END>>>\n\n"
            f"Do not add explanation outside the patch blocks."
        )

    def _indexed_files(self) -> set:
        """Return relative file paths currently indexed in the memory store."""
        try:
            rows = self.store._conn.execute(
                "SELECT metadata_json FROM memories WHERE metadata_json LIKE '%\"file\"%'"
            ).fetchall()
            files: set = set()
            for (meta_json,) in rows:
                meta = json.loads(meta_json) if meta_json else {}
                f = meta.get("file") or meta.get("source")
                if f:
                    # Normalise to relative path from repo root
                    try:
                        files.add(str(Path(f).resolve().relative_to(self.repo_root)))
                    except ValueError:
                        files.add(f)
            return files
        except Exception:
            return set()

    def _is_allowed_file(self, rel_path: str, indexed: set) -> bool:
        if _PROTECTED_RE.match(rel_path):
            return False
        # Allow if indexed OR if the indexed set is empty (sandbox not yet populated)
        return not indexed or rel_path in indexed

    def _build_repair_prompt(self, task: DreamTask, test_log: str) -> str:
        """Prompt for self-correction: re-send task description + failure log."""
        context = ""
        try:
            context = self.store.get_context(task.description)
        except Exception:
            pass
        return (
            f"You are an autonomous coding agent in REPAIR mode.\n"
            f"Your previous attempt to complete the task below introduced test "
            f"failures.  Study the pytest output and propose corrected file patches.\n\n"
            f"Task: {task.title}\n"
            f"Description:\n{task.description}\n\n"
            f"Memory context:\n{context}\n\n"
            f"Pytest failure output:\n{test_log[-3000:]}\n\n"
            f"Return ONLY corrected file patches in the format:\n"
            f"<<<FILE: path/to/file.py>>>\n"
            f"<full corrected file content>\n"
            f"<<<END>>>\n\n"
            f"Do not add explanation outside the patch blocks."
        )

    def _run_tests_with_output(self) -> tuple[bool, str]:
        """Run the test gate and return (passed, stdout+stderr)."""
        try:
            result = subprocess.run(
                self.test_cmd.split(),
                cwd=self.repo_root,
                capture_output=True,
                text=True,
                timeout=300,
            )
            output = (result.stdout or "") + (result.stderr or "")
            return result.returncode == 0, output
        except Exception as exc:
            return False, str(exc)

    def _run_tests(self) -> bool:
        ok, _ = self._run_tests_with_output()
        return ok

    def _check_rate_limit(self, bypass: bool = False) -> None:
        """Raise RuntimeError if a dream session ran within the last hour."""
        if bypass:
            return
        try:
            report_entries = [
                e for e in self.store._conn.execute(
                    "SELECT metadata_json FROM memories "
                    "WHERE metadata_json LIKE '%\"__tag__\": \"__dream_report__%' "
                    f"  AND created_at >= {time.time() - _RATE_LIMIT_SECS}"
                ).fetchall()
            ]
            if report_entries:
                raise RuntimeError(
                    "Rate limit: a dream session already ran within the last hour. "
                    "Pass force=True to override."
                )
        except RuntimeError:
            raise
        except Exception:
            pass  # Missing column or DB error → allow session

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git"] + list(args),
            cwd=self.repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout


# ── Patch parsing ─────────────────────────────────────────────────────────────

def _parse_patches(response: str) -> dict[str, str]:
    """
    Extract ``<<<FILE: path>>>`` / ``<<<END>>>`` blocks from an LLM response.

    Returns a dict mapping relative path → full file content.
    """
    pattern = re.compile(
        r"<<<FILE:\s*(?P<path>[^\n>]+)>>>\n(?P<content>.*?)<<<END>>>",
        re.DOTALL,
    )
    return {m.group("path").strip(): m.group("content") for m in pattern.finditer(response)}


def _parse_generated_tasks(response: str) -> list[DreamTask]:
    """
    Parse ``TASK:`` / ``DESCRIPTION:`` / ``PRIORITY:`` / ``FILES:`` blocks
    from an LLM task-generation response.

    Returns a list of :class:`DreamTask` instances.
    """
    tasks: list[DreamTask] = []
    # Split on TASK: boundaries
    blocks = re.split(r"(?m)^TASK:", response)
    for block in blocks[1:]:  # first element is before the first TASK:
        lines = block.strip().splitlines()
        if not lines:
            continue
        title = lines[0].strip()
        description = ""
        priority    = 10
        files: list[str] = []
        for line in lines[1:]:
            m_desc = re.match(r"DESCRIPTION:\s*(.*)", line, re.IGNORECASE)
            m_prio = re.match(r"PRIORITY:\s*(\d+)", line, re.IGNORECASE)
            m_file = re.match(r"FILES:\s*(.*)", line, re.IGNORECASE)
            if m_desc:
                description = m_desc.group(1).strip()
            elif m_prio:
                try:
                    priority = int(m_prio.group(1))
                except ValueError:
                    pass
            elif m_file:
                raw = m_file.group(1).strip()
                if raw.upper() != "UNKNOWN":
                    files = [f.strip() for f in raw.split(",") if f.strip()]
        if title:
            tasks.append(DreamTask(
                title        = title,
                description  = description or title,
                target_files = files,
                priority     = max(1, min(priority, 20)),
            ))
    return tasks


# ── DreamScheduler ────────────────────────────────────────────────────────────

class DreamScheduler:
    """
    Background daemon that auto-triggers a :class:`DreamSandbox` session when
    the system has been idle for *idle_minutes*.

    Usage::

        sandbox   = DreamSandbox(repo_root, store, llm_fn=my_llm)
        scheduler = DreamScheduler(sandbox, idle_minutes=20, mode="rem")
        scheduler.start()   # non-blocking
        # ... system runs, dreams autonomously during idle ...
        scheduler.stop()

    Parameters
    ----------
    sandbox:       Configured :class:`DreamSandbox` instance.
    idle_minutes:  Minutes of inactivity before a session is triggered.
    mode:          ``"dream"`` (passive) or ``"rem"`` (iterative self-correction).
    rem_config:    :class:`REMConfig` for REM mode; ignored in dream mode.
    poll_seconds:  How often the scheduler checks for idleness.
    """

    def __init__(
        self,
        sandbox:      DreamSandbox,
        idle_minutes: float       = 20.0,
        mode:         str         = "rem",
        rem_config:   REMConfig | None = None,
        poll_seconds: float       = 60.0,
    ) -> None:
        self.sandbox      = sandbox
        self.idle_seconds = idle_minutes * 60.0
        self.mode         = mode
        self.rem_config   = rem_config or REMConfig()
        self.poll_seconds = poll_seconds
        self._last_active = time.monotonic()
        self._stop_event  = threading.Event()
        self._thread: threading.Thread | None = None

    def touch(self) -> None:
        """Call this whenever the user is active to reset the idle clock."""
        self._last_active = time.monotonic()

    def start(self) -> None:
        """Start the background scheduler thread."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="total_recall.dream_scheduler",
            daemon=True,
        )
        self._thread.start()
        log.info("dream scheduler: started (idle_minutes=%.1f, mode=%s)",
                 self.idle_seconds / 60, self.mode)

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the scheduler to stop and wait for it to exit."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop_event.wait(timeout=self.poll_seconds):
            idle_secs = time.monotonic() - self._last_active
            if idle_secs >= self.idle_seconds:
                log.info("dream scheduler: system idle for %.0fs — triggering %s session",
                         idle_secs, self.mode)
                try:
                    if self.mode == "rem":
                        self.sandbox.run_rem([], config=self.rem_config)
                    else:
                        self.sandbox.run([])
                except RuntimeError as exc:
                    # Rate limit hit — back off for the full rate-limit window
                    log.info("dream scheduler: %s", exc)
                    self._stop_event.wait(timeout=_RATE_LIMIT_SECS)
                except Exception as exc:
                    log.error("dream scheduler: session error: %s", exc)
                # Reset the idle clock after a session so we wait another full
                # idle_minutes before the next trigger.
                self._last_active = time.monotonic()
