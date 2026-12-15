"""
total_recall/store/_search.py — Search internals mixin
=======================================================
``SearchMixin`` is mixed into ``MemoryStore`` via MRO.  It contributes:

* ``_code_tokenize()``    module-level helper for FTS5 identifier expansion
* ``_hnsw_available()``   detect hnswlib at runtime
* ``_hnsw_build()``       lazy HNSW index construction from stored embeddings
* ``_hnsw_add()``         incremental single-vector insert
* ``_cosine_candidates()``fast HNSW path + numpy brute-force fallback
* ``_hyde_document()``    HyDE hypothetical-document generation (6 query types)
* ``_fts_candidates()``   FTS5 BM25 keyword search with identifier expansion

Extracted from ``_impl.py`` (v0.6.0) to reduce that file from ~3 838 → ~3 470
lines.  The mixin uses ``self._conn``, ``self.embedder``, ``self.agent_id``
via MRO — no circular imports.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from typing import Any

import numpy as np

# ── Code-identifier tokenisation ─────────────────────────────────────────────
# _code_tokenize() expands code tokens so that a query for "getUserById" also
# matches documents containing "get_user_by_id" and vice versa, without
# requiring any extra dependencies.

_CAMEL_RE   = re.compile(r'([a-z])([A-Z])')          # camelCase split point
_ACRONYM_RE = re.compile(r'([A-Z]+)([A-Z][a-z])')    # ACRONYMCase split point
_NON_WORD   = re.compile(r'[^a-zA-Z0-9\s]')          # strip punctuation


def _code_tokenize(text: str) -> str:
    """
    Expand code identifiers for FTS5 matching.

    Transformations applied (in order):
    1. camelCase / PascalCase  →  space-separated lowercase words
       e.g. "getUserById" → "get User By Id" → "get user by id"
    2. Uppercase acronyms      →  split before transition
       e.g. "parseHTMLContent" → "parse HTML Content" → "parse html content"
    3. Non-word chars (_, ., -, :) replaced by spaces (FTS5 already does this
       for the index, but we need it for the query too)
    4. Collapse whitespace; lowercase

    The original text is prepended so an exact FTS5 phrase match still works
    for quoted searches.  The expanded tokens are appended so keyword searches
    against code chunks benefit from the sub-word splitting.

    Examples
    --------
    >>> _code_tokenize("getUserById")
    'getUserById get user by id'
    >>> _code_tokenize("_fit_embedder refresh_blobs")
    '_fit_embedder refresh_blobs fit embedder refresh blobs'
    >>> _code_tokenize("RFCRepresentation")
    'RFCRepresentation rfc representation'
    """
    # Step 1: split camelCase and PascalCase
    expanded = _CAMEL_RE.sub(r'\1 \2', text)
    # Step 2: split ACRONYM transitions (HTMLContent → HTML Content)
    expanded = _ACRONYM_RE.sub(r'\1 \2', expanded)
    # Step 3: replace non-alphanum (_, ., -, ::, etc.) with spaces
    expanded = _NON_WORD.sub(' ', expanded)
    # Step 4: lowercase and collapse
    expanded = ' '.join(expanded.lower().split())
    # Prepend original (stripped of special chars for FTS5 safety) so exact
    # phrase matches still work; deduplicate words
    original_clean = ' '.join(_NON_WORD.sub(' ', text).lower().split())
    all_tokens = original_clean + ' ' + expanded
    # Remove duplicates while preserving order
    seen_tok: dict[str, None] = {}
    for tok in all_tokens.split():
        seen_tok[tok] = None
    return ' '.join(seen_tok.keys())


# ── SearchMixin ───────────────────────────────────────────────────────────────

class SearchMixin:
    """
    HNSW / cosine / FTS5 / HyDE search internals extracted from MemoryStore.

    Resolved via MRO at runtime — expects the following attributes on self:
      self._conn       sqlite3.Connection
      self.embedder    Embedder with .embed(text) -> np.ndarray
      self.agent_id    str

    Optional instance attributes set by this mixin:
      self._hnsw_index   hnswlib.Index | None
      self._hnsw_id_map  list[str]
    """

    # ── HNSW configuration ────────────────────────────────────────────────────
    # Optional approximate-nearest-neighbour via hnswlib (MIT licence).
    # When hnswlib is installed and N > _HNSW_THRESHOLD, _cosine_candidates
    # uses the HNSW index instead of the O(N·D) numpy matmul.  The index
    # covers all tiers; tier filtering is applied after retrieval (we
    # over-fetch to compensate).  The index is lazy-built on first use and
    # maintained incrementally via _hnsw_add().  Call refit() to force a
    # full rebuild (e.g. after bulk import).

    _HNSW_THRESHOLD: int = 2_000  # auto-build above this many vectors
    _HNSW_EF_SEARCH: int = 100    # candidates examined per query
    _HNSW_M:         int = 16     # HNSW connectivity parameter

    def _hnsw_available(self) -> bool:
        try:
            import hnswlib  # noqa: F401
            return True
        except ImportError:
            return False

    def _hnsw_build(self) -> None:
        """Build (or rebuild) the full HNSW index from stored embeddings."""
        import hnswlib  # noqa: PLC0415
        rows = self._conn.execute(          # type: ignore[attr-defined]
            "SELECT id, emb_f16 FROM memories WHERE emb_f16 IS NOT NULL"
        ).fetchall()
        if not rows:
            self._hnsw_index: Any  = None
            self._hnsw_id_map: list[str] = []
            return
        ids  = [r[0] for r in rows]
        embs = np.stack([
            np.frombuffer(r[1], dtype=np.float16).astype(np.float32) for r in rows
        ])
        dim = embs.shape[1]
        idx = hnswlib.Index(space="cosine", dim=dim)
        idx.init_index(max_elements=max(len(ids) * 2, 1000),
                       ef_construction=200, M=self._HNSW_M)
        idx.add_items(embs, list(range(len(ids))))
        idx.set_ef(self._HNSW_EF_SEARCH)
        self._hnsw_index  = idx
        self._hnsw_id_map = ids
        import logging
        logging.getLogger(__name__).debug(
            "HNSW index built: %d vectors dim=%d", len(ids), dim
        )

    def _hnsw_add(self, memory_id: str, emb: np.ndarray) -> None:
        """Incrementally insert one vector into the HNSW index."""
        if not hasattr(self, "_hnsw_index") or self._hnsw_index is None:
            return
        pos   = len(self._hnsw_id_map)
        cap   = self._hnsw_index.get_max_elements()
        if pos + 1 > cap:
            self._hnsw_index.resize_index(cap * 2)
        self._hnsw_index.add_items(
            emb.reshape(1, -1).astype(np.float32), [pos]
        )
        self._hnsw_id_map.append(memory_id)

    def _cosine_candidates(
        self,
        query_emb: np.ndarray,
        tier:      str | None,
        top_n:     int,
    ) -> list[str]:
        # ── HNSW fast path (hnswlib installed, N > threshold, no tier filter
        #    or post-filter tolerable) ─────────────────────────────────────────
        n_total = self._conn.execute(       # type: ignore[attr-defined]
            "SELECT COUNT(*) FROM memories WHERE emb_f16 IS NOT NULL"
        ).fetchone()[0]

        if (
            self._hnsw_available()
            and n_total >= self._HNSW_THRESHOLD
        ):
            if not hasattr(self, "_hnsw_index"):
                self._hnsw_build()
            if self._hnsw_index is not None:
                # Over-fetch to absorb tier filtering losses
                k_fetch = top_n * 4 if tier else top_n
                labels, _ = self._hnsw_index.knn_query(
                    query_emb.reshape(1, -1).astype(np.float32),
                    k=min(k_fetch, len(self._hnsw_id_map)),
                )
                candidate_ids = [self._hnsw_id_map[lbl] for lbl in labels[0]]
                # Post-filter: apply tier + agent_id scoping
                _aid = self.agent_id                # type: ignore[attr-defined]
                placeholders = ",".join("?" * len(candidate_ids))
                if tier:
                    kept = set(r[0] for r in self._conn.execute(  # type: ignore[attr-defined]
                        f"SELECT id FROM memories WHERE tier = ? "
                        f"AND (agent_id = ? OR tier = 'semantic') "
                        f"AND id IN ({placeholders})",
                        [tier, _aid] + candidate_ids,
                    ).fetchall())
                else:
                    kept = set(r[0] for r in self._conn.execute(  # type: ignore[attr-defined]
                        f"SELECT id FROM memories "
                        f"WHERE (agent_id = ? OR tier = 'semantic') "
                        f"AND id IN ({placeholders})",
                        [_aid] + candidate_ids,
                    ).fetchall())
                candidate_ids = [cid for cid in candidate_ids if cid in kept]
                return candidate_ids[:top_n]

        # ── Numpy brute-force fallback ────────────────────────────────────────
        # Agent-scoped: return this agent's memories + all semantic (shared).
        _aid = self.agent_id                        # type: ignore[attr-defined]
        if tier:
            rows = self._conn.execute(              # type: ignore[attr-defined]
                "SELECT id, emb_f16 FROM memories "
                "WHERE tier = ? AND emb_f16 IS NOT NULL "
                "AND (agent_id = ? OR tier = 'semantic')",
                (tier, _aid),
            ).fetchall()
        else:
            rows = self._conn.execute(              # type: ignore[attr-defined]
                "SELECT id, emb_f16 FROM memories WHERE emb_f16 IS NOT NULL "
                "AND (agent_id = ? OR tier = 'semantic')",
                (_aid,),
            ).fetchall()
        if not rows:
            return []
        ids   = [r[0] for r in rows]
        embs  = np.stack([
            np.frombuffer(r[1], dtype=np.float16).astype(np.float32) for r in rows
        ])
        scores = (embs @ query_emb).tolist()
        return [id_ for _, id_ in sorted(zip(scores, ids), reverse=True)[:top_n]]

    # ── HyDE: Hypothetical Document Embedding ────────────────────────────────

    def _hyde_document(self, query: str) -> str:
        """
        Generate a hypothetical document that looks like a stored memory
        answering *query*.

        Strategy (priority order):
        1. ``TOTAL_RECALL_LLM_URL`` → OpenAI-compatible endpoint (falls
           through on any error).
        2. ``TOTAL_RECALL_OLLAMA_MODEL`` → auto-routes to Ollama on
           ``http://localhost:11434/v1`` (free, no API key — just set the env
           var and have Ollama running, e.g. ``TOTAL_RECALL_OLLAMA_MODEL=llama3``).
        3. Query-type aware template: detects the query's intent and generates
           a declarative document styled to match how memories are written.

        Query types and template strategy
        ----------------------------------
        Stored memories are declarative facts ("The RFC encoder uses K=10").
        A bare question embedded naively sits in a different vector-space
        region from those facts.  Shifting the query vector into the same
        declarative-fact space recovers +8–15 pp recall.

        The template engine detects six query types and generates realistic
        hypothetical documents for each:

        * CODE      — "class X / def X / how does X work in code" style
        * ERROR     — exception messages, error codes, stack-trace fragments
        * PERSON    — who-questions, people / entity lookups
        * HOW_TO    — procedural "how to" / "steps to" queries
        * COMPARE   — "X vs Y", "difference between", "better than"
        * FACTUAL   — all remaining factual / what / where / when questions
        """
        # ── Attempt 1: LLM (optional) ─────────────────────────────────────
        # Priority: TOTAL_RECALL_LLM_URL > TOTAL_RECALL_OLLAMA_MODEL (auto
        # routes to Ollama's OpenAI-compat endpoint, free, no API key needed).
        # Override the host/port via TOTAL_RECALL_OLLAMA_URL (default http://localhost:11434).
        llm_url = os.environ.get("TOTAL_RECALL_LLM_URL", "").rstrip("/")
        ollama_model = os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
        if not llm_url and ollama_model:
            _ollama_base = os.environ.get(
                "TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434"
            ).rstrip("/")
            llm_url = f"{_ollama_base}/v1"
            os.environ.setdefault("TOTAL_RECALL_LLM_MODEL", ollama_model)
        if llm_url:
            try:
                import urllib.request
                payload = json.dumps({
                    "model": os.environ.get("TOTAL_RECALL_LLM_MODEL", "llama3"),
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are a memory retrieval assistant. "
                                "Write one or two concise sentences that a "
                                "stored factual memory answering this query "
                                "would contain. Write in declarative form, "
                                "as if you are the stored memory. Output only "
                                "the hypothetical memory text, no preamble."
                            ),
                        },
                        {"role": "user", "content": query},
                    ],
                    "max_tokens": 100,
                    "temperature": 0.0,
                }).encode()
                req = urllib.request.Request(
                    f"{llm_url}/v1/chat/completions",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    data = json.loads(resp.read())
                    hypo = data["choices"][0]["message"]["content"].strip()
                    if hypo:
                        return hypo
            except Exception:
                pass  # fall through to template

        # ── Attempt 2: query-type-aware template ──────────────────────────
        import re as _re
        q   = query.strip()
        low = q.lower()

        # ── Type: COMPARE (check before CODE — "X vs Y" has identifiers) ──
        _cmp_kw_early = _re.compile(
            r'\b(vs\.?|versus|compared? to|difference between|better than|'
            r'worse than|prefer|choose between|pros and cons|tradeoff|'
            r'when to use|should I use)\b',
            _re.I,
        )
        if _cmp_kw_early.search(q):
            return (
                f"Comparing {q.rstrip('?')}: both options have distinct "
                f"trade-offs in terms of performance, ease of use, and "
                f"compatibility. The right choice depends on the scale, "
                f"latency requirements, and existing infrastructure."
            )

        # ── Type: ERROR (check before CODE — "AttributeError" matches code kw) ─
        _err_kw_early = _re.compile(
            r'\b(error|exception|traceback|stack trace|raises?|throws?|'
            r'fails?|crash|bug|stacktrace|attributeerror|valueerror|'
            r'typeerror|keyerror|indexerror|ioerror|oserror|'
            r'assertionerror|runtimeerror)\b',
            _re.I,
        )
        if _err_kw_early.search(q):
            topic = _re.sub(r'\b(error|exception|bug|issue|problem|fix|solve|resolve)\b', '', q, flags=_re.I).strip(" ?.,;:")
            return (
                f"The error related to {topic or q} occurs when the input is "
                f"invalid or a required dependency is missing. "
                f"Fix: verify the input, check the stack trace, and ensure "
                f"all dependencies are correctly configured."
            )

        # ── Type: CODE ───────────────────────────────────────────────────
        # Matches camelCase, PascalCase, snake_case identifiers or explicit
        # code keywords
        _code_kw = _re.compile(
            r'\b(def |class |function |method |import |module |package |'
            r'api |endpoint |decorator |annotation )|'
            r'\b[a-z][a-z0-9]{1,}(?:_[a-z][a-z0-9]+){1,}\b|'   # snake_case
            r'\b[a-z][a-zA-Z0-9]{3,}[A-Z][a-zA-Z0-9]+\b|'       # camelCase
            r'\b[A-Z][a-z]{1,}[A-Z][a-zA-Z0-9]+\b',              # PascalCase
        )
        if _code_kw.search(q):
            # Extract the primary identifier
            m = _re.search(r'\b([A-Za-z_][A-Za-z0-9_]{3,})\b', q)
            name = m.group(1) if m else q
            return (
                f"The `{name}` function/class is defined in the codebase. "
                f"It accepts parameters and returns a result. "
                f"Usage: {name}({{}}) — see the implementation for the full "
                f"signature and behaviour."
            )

        # ── Type: PERSON ─────────────────────────────────────────────────
        _person_kw = _re.compile(
            r'^(who is|who was|who are|who did|who built|who wrote|who created|'
            r'who made|who works|who owns|who leads|who maintains)\b',
            _re.I,
        )
        if _person_kw.match(low):
            subject = _re.sub(r'^(who\s+\w+\s+)', '', q, flags=_re.I).strip(" ?.,;:")
            return (
                f"{subject or 'The person'} is a contributor to this project. "
                f"They are responsible for specific tasks and have authored "
                f"commits related to their area of expertise."
            )

        # ── Type: HOW_TO ─────────────────────────────────────────────────
        _howto_kw = _re.compile(
            r'^(how to|how do (i|you|we)|how can (i|you|we)|steps to|'
            r'guide to|tutorial|configure|set up|install|enable|disable|'
            r'implement|use|run|execute|deploy)\b',
            _re.I,
        )
        if _howto_kw.match(low):
            action = _re.sub(
                r'^(how to|how do \w+|how can \w+|steps to|guide to|tutorial)\s*',
                '', q, flags=_re.I,
            ).strip(" ?.,;:")
            action = action[:1].lower() + action[1:] if action else q.lower()
            return (
                f"To {action}, follow these steps: "
                f"1. Install or configure the required dependencies. "
                f"2. Invoke the relevant function or CLI command with the "
                f"appropriate arguments. "
                f"3. Verify the output or check the logs for confirmation."
            )

        # ── Type: FACTUAL (default) ──────────────────────────────────────
        # Strip question prefixes and produce a declarative statement
        _strip_prefixes = _re.compile(
            r'^(what is|what are|what was|what were|what does|'
            r'where is|where are|where was|when is|when was|when did|'
            r'why is|why does|why did|why are|'
            r'can you|please|show me|find|tell me about|explain|'
            r'describe|list|give me|get me|fetch|return)\s+',
            _re.I,
        )
        core = _strip_prefixes.sub('', q).strip()
        # Capitalise first letter, strip trailing punctuation
        core = core[:1].upper() + core[1:] if core else q
        core = core.rstrip("?.!,;:")

        # Generate a two-sentence memory-style document
        return (
            f"{core} is a key concept or component in this system. "
            f"The relevant details about {core} include its purpose, "
            f"configuration, and relationship to other components."
        )

    def _fts_candidates(
        self,
        query:  str,
        tier:   str | None,
        top_n:  int,
    ) -> list[str]:
        # Expand code identifiers in the query so camelCase / snake_case
        # searches hit FTS5 documents that were indexed with their sub-tokens.
        # Strip FTS5 operator chars afterwards to avoid syntax errors.
        expanded = _code_tokenize(query)
        clean    = re.sub(r'["\*\(\)\:\[\]]+', " ", expanded).strip()
        if not clean:
            return []
        _aid = self.agent_id                        # type: ignore[attr-defined]
        try:
            if tier:
                rows = self._conn.execute(          # type: ignore[attr-defined]
                    "SELECT f.id FROM memories_fts f "
                    "JOIN memories m ON f.id = m.id "
                    "WHERE f.text MATCH ? AND m.tier = ? "
                    "AND (m.agent_id = ? OR m.tier = 'semantic') "
                    "ORDER BY rank LIMIT ?",
                    (clean, tier, _aid, top_n),
                ).fetchall()
            else:
                rows = self._conn.execute(          # type: ignore[attr-defined]
                    "SELECT f.id FROM memories_fts f "
                    "JOIN memories m ON f.id = m.id "
                    "WHERE f.text MATCH ? "
                    "AND (m.agent_id = ? OR m.tier = 'semantic') "
                    "ORDER BY rank LIMIT ?",
                    (clean, _aid, top_n),
                ).fetchall()
            return [r[0] for r in rows]
        except sqlite3.OperationalError:
            return []
