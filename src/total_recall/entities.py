"""
total_recall/entities.py — Entity extraction and knowledge graph
================================================================

Extracts named entities from memory text and stores a typed relationship graph
in SQLite.  This closes the capability gap vs mem0/Zep (entity graph) without
requiring spacy or any NLP dependencies.

When spacy is installed with an English model (``python -m spacy download
en_core_web_sm``), NER quality improves significantly for person/org/location
entities.  The rule-based fallback works well for developer-centric content
(code identifiers, tech names, versions) which spacy handles poorly anyway.

Entity types
------------
  PERSON    — Proper names: "Alice", "Bob Smith"
  ORG       — Organizations: "OpenAI", "Google DeepMind"
  LOCATION  — Places: "London", "San Francisco"
  CODE      — Code identifiers: "getUserById", "MemoryStore", "store.py"
  TECH      — Technologies: "Python", "SQLite", "HNSW"
  VERSION   — Version strings: "v0.3.9", "3.14.4"
  TEMPORAL  — Dates / times: "2026-06-01", "last Tuesday"
  CONCEPT   — Technical/abstract concepts: "embedding", "BM25", "tier model"
  UNKNOWN   — Anything else that looks entity-like

Relations (stored in entity_relations table)
--------------------------------------------
  IS_A        — "Python is a language"
  USES        — "Total Recall uses SQLite"
  CREATED     — "Alice created the RFC encoder"
  WORKS_ON    — "Alice is working on the embedding layer"
  DEPENDS_ON  — "the store depends on numpy"
  CALLS       — "store() calls encode()"
  REPORTED    — "Alice reported a bug"
  PART_OF     — "BruteForceIndex is part of Total Recall"
  AUTHORED    — "Alice authored the RFC paper"

Quick API
---------
  from total_recall.entities import EntityExtractor

  extractor = EntityExtractor()
  entities  = extractor.extract("Alice is working on the RFC encoder in Python")
  # → [Entity("Alice", PERSON), Entity("RFC encoder", CODE), Entity("Python", TECH)]

  # Automatic extraction via MemoryStore
  store = MemoryStore("mem.db")
  mid = store.remember("Alice uses Python to build the RFC encoder")
  store.find_memories_by_entity("Alice")      # → list of memory dicts
  store.get_entity_graph()                    # → full graph dict
  store.get_related_entities("Alice")         # → entities 1 hop away from Alice
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

# ── Try spacy ─────────────────────────────────────────────────────────────────
try:
    import spacy as _spacy_lib  # type: ignore[import-not-found]
    _SPACY_AVAILABLE = True
except ImportError:
    _spacy_lib = None
    _SPACY_AVAILABLE = False

# ── Known technology / tool names ─────────────────────────────────────────────
_TECH_ENTITIES: frozenset[str] = frozenset({
    # Languages
    "Python", "JavaScript", "TypeScript", "Rust", "Go", "Java", "C++", "C#",
    "Ruby", "PHP", "Scala", "Kotlin", "Swift", "Lua", "Haskell", "Elixir",
    # Databases
    "SQL", "SQLite", "Postgres", "PostgreSQL", "MySQL", "MongoDB", "Redis",
    "DynamoDB", "Cassandra", "ClickHouse", "DuckDB",
    # ML / embedding
    "numpy", "PyTorch", "TensorFlow", "JAX", "scikit-learn", "Hugging Face",
    "sentence-transformers", "spaCy", "NLTK", "Transformers",
    # Search / vector
    "HNSW", "BM25", "FTS5", "BM25F", "Pinecone", "Weaviate", "Chroma", "Faiss",
    "Elasticsearch", "OpenSearch", "Milvus", "Qdrant",
    # LLM / AI
    "OpenAI", "Anthropic", "Claude", "GPT", "GPT-4", "LLaMA", "Mistral",
    "Ollama", "LangChain", "LlamaIndex", "AutoGen", "CrewAI",
    # Memory systems (competitive context)
    "mem0", "Zep", "Letta", "MemGPT", "LangMem", "Total Recall",
    # Protocols / formats
    "MCP", "REST", "GraphQL", "JSON", "YAML", "TOML", "Protobuf", "gRPC",
    # Infrastructure
    "Docker", "Kubernetes", "AWS", "GCP", "Azure",
    "GitHub", "Git", "GitLab",
    # Editors
    "VSCode", "VS Code", "Vim", "Neovim", "JetBrains",
    # OS / platform
    "Linux", "macOS", "Windows", "Ubuntu", "Debian",
    # Internal project symbols
    "RFC", "RFT", "DCT", "HNSW", "BruteForceIndex", "MemoryStore",
    "RFCEncoder", "RFCDecoder", "EntityExtractor",
})

# ── Compiled regex patterns ───────────────────────────────────────────────────
_VERSION_RE  = re.compile(r'\bv\d+\.\d+(?:\.\d+)?(?:[-_.]\w+)?\b|\b\d+\.\d+\.\d+\b')
_TEMPORAL_RE = re.compile(
    r'\b\d{4}-\d{2}-\d{2}\b'
    r'|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b',
    re.I,
)
_CAMEL_RE   = re.compile(r'\b[a-z][a-zA-Z0-9]{3,}[A-Z][a-zA-Z0-9]*\b')          # camelCase
_PASCAL_RE  = re.compile(r'\b[A-Z][a-z][a-zA-Z0-9]{2,}(?:[A-Z][a-zA-Z0-9]*)?\b') # PascalCase
_SNAKE_RE   = re.compile(r'\b[a-z][a-z0-9]{1,}(?:_[a-z][a-z0-9]{1,})+\b')       # snake_case
_PROPER_RE  = re.compile(r'\b([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20}){0,3})\b')  # Title Case
_SENT_SPLIT = re.compile(r'(?<![A-Za-z]\.[A-Za-z])(?<!\d\.\d)\.(?=\s+[A-Z])|[!?](?=\s)')

_SPACY_TYPE_MAP = {
    "PERSON": "PERSON", "ORG": "ORG", "GPE": "LOCATION",
    "LOC": "LOCATION", "PRODUCT": "TECH", "WORK_OF_ART": "CONCEPT",
    "FAC": "LOCATION", "NORP": "ORG", "EVENT": "CONCEPT",
    "LANGUAGE": "TECH", "LAW": "CONCEPT",
}

# Verb patterns for relation extraction: (pattern, relation_type, confidence)
_RELATION_PATTERNS: list[tuple[re.Pattern, str, float]] = [
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+(?:is|are)\s+(?:a|an|the)\s+([\w\s]{1,30}?)\b(?=[,.]|\s(?:that|which|and|or|$))', re.I),
     "IS_A", 0.80),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+uses?\s+([\w\s]{1,30}?)\b', re.I), "USES", 0.85),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+(?:created?|wrote?|built?|authored?|implemented?)\s+([\w\s]{1,30}?)\b', re.I), "CREATED", 0.85),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+(?:works?\s+on|working\s+on|is\s+working\s+on)\s+([\w\s]{1,30}?)\b', re.I), "WORKS_ON", 0.90),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+depends?\s+on\s+([\w\s]{1,30}?)\b', re.I), "DEPENDS_ON", 0.90),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+calls?\s+([\w\s]{1,20}?)\b', re.I), "CALLS", 0.80),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+reported?\s+([\w\s]{1,30}?)\b', re.I), "REPORTED", 0.75),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+is\s+part\s+of\s+([\w\s]{1,30}?)\b', re.I), "PART_OF", 0.85),
    (re.compile(r'\b(\w[\w\s]{0,20}?)\s+(?:maintains?|owns?|leads?)\s+([\w\s]{1,30}?)\b', re.I), "AUTHORED", 0.80),
]


@dataclass
class Entity:
    """A named entity extracted from memory text."""
    id:        str = field(default_factory=lambda: str(uuid.uuid4()))
    name:      str = ""
    type:      str = "UNKNOWN"
    canonical: str = ""

    def __post_init__(self) -> None:
        if not self.canonical:
            self.canonical = self.name.lower().strip()


@dataclass
class EntityRelation:
    """A typed directed relation between two entities."""
    from_id:    str
    relation:   str
    to_id:      str
    confidence: float
    memory_id:  str = ""
    id:         int = 0


class EntityExtractor:
    """
    Named entity recognition with optional spacy enhancement.

    Works without any extra dependencies (rule-based NER).  Loading spacy with
    an English model gives significantly better PERSON/ORG/LOCATION extraction.

    Example
    -------
      ex = EntityExtractor()
      entities = ex.extract("Alice is working on the RFC encoder in Python")
      rels = ex.extract_relations("Alice uses Python", entities, memory_id="abc")
    """

    def __init__(self) -> None:
        self._nlp: Any = None
        if _SPACY_AVAILABLE:
            try:
                self._nlp = _spacy_lib.load("en_core_web_sm")  # type: ignore
            except OSError:
                pass  # model not downloaded — silent fallback

    @property
    def backend(self) -> str:
        return "spacy" if self._nlp is not None else "rules"

    # ── Public API ────────────────────────────────────────────────────────────

    def extract(self, text: str) -> list[Entity]:
        """Extract entities from *text*.  Returns de-duplicated list."""
        if self._nlp is not None:
            return self._extract_spacy(text)
        return self._extract_rules(text)

    def extract_relations(
        self,
        text: str,
        entities: list[Entity],
        memory_id: str = "",
    ) -> list[EntityRelation]:
        """Extract typed directed relations between entity pairs in *text*."""
        if len(entities) < 2:
            return []
        return _extract_relations_rules(text, entities, memory_id)

    # ── spacy path ────────────────────────────────────────────────────────────

    def _extract_spacy(self, text: str) -> list[Entity]:
        doc = self._nlp(text[:2000])  # cap for speed
        seen: dict[str, Entity] = {}
        for ent in doc.ents:
            etype = _SPACY_TYPE_MAP.get(ent.label_, "UNKNOWN")
            canonical = ent.text.lower().strip()
            if canonical and len(canonical) >= 2 and canonical not in seen:
                seen[canonical] = Entity(name=ent.text.strip(), type=etype, canonical=canonical)
        # Layer code/version/tech rules on top — spacy misses these
        for e in _extract_code_and_version(text):
            if e.canonical not in seen:
                seen[e.canonical] = e
        for e in _extract_tech(text, seen):
            if e.canonical not in seen:
                seen[e.canonical] = e
        return [e for e in seen.values() if _is_meaningful(e.name)]

    # ── rule-based path ───────────────────────────────────────────────────────

    def _extract_rules(self, text: str) -> list[Entity]:
        seen: dict[str, Entity] = {}

        # 1. Version strings (v0.3.9, 3.14.4)
        for m in _VERSION_RE.finditer(text):
            c = m.group().lower()
            if c not in seen:
                seen[c] = Entity(name=m.group(), type="VERSION", canonical=c)

        # 2. Date/time expressions
        for m in _TEMPORAL_RE.finditer(text):
            c = m.group().lower()
            if c not in seen:
                seen[c] = Entity(name=m.group(), type="TEMPORAL", canonical=c)

        # 3. Known technology names
        for e in _extract_tech(text, seen):
            seen[e.canonical] = e

        # 4. Code identifiers (camelCase, PascalCase, snake_case)
        for e in _extract_code_and_version(text):
            if e.canonical not in seen:
                seen[e.canonical] = e

        # 5. Title Case proper nouns (not at sentence start)
        for sent in _SENT_SPLIT.split(text):
            body = re.sub(r'^\s*[A-Z]\S*\s+', '', sent.strip())
            for m in _PROPER_RE.finditer(body):
                name = m.group().strip()
                c = name.lower()
                if c in seen or not _is_meaningful(name):
                    continue
                # Two Title Case words → likely a person name
                if re.match(r'^[A-Z][a-z]{1,15}\s+[A-Z][a-z]{2,15}$', name):
                    seen[c] = Entity(name=name, type="PERSON", canonical=c)
                elif name in _TECH_ENTITIES:
                    seen[c] = Entity(name=name, type="TECH", canonical=c)
                else:
                    seen[c] = Entity(name=name, type="ORG", canonical=c)

        return [e for e in seen.values() if _is_meaningful(e.name)]


# ── Module-level helpers (used by both paths) ─────────────────────────────────

def _extract_tech(text: str, exclude: dict[str, Any] | None = None) -> list[Entity]:
    exclude = exclude or {}
    found = []
    for tech in _TECH_ENTITIES:
        if re.search(r'\b' + re.escape(tech) + r'\b', text, re.I):
            c = tech.lower()
            if c not in exclude:
                found.append(Entity(name=tech, type="TECH", canonical=c))
    return found


def _extract_code_and_version(text: str) -> list[Entity]:
    seen: set[str] = set()
    found: list[Entity] = []
    for m in _CAMEL_RE.finditer(text):
        name = m.group()
        c = name.lower()
        if c not in seen and len(name) >= 4:
            seen.add(c)
            found.append(Entity(name=name, type="CODE", canonical=c))
    for m in _PASCAL_RE.finditer(text):
        name = m.group()
        c = name.lower()
        if c not in seen and len(name) >= 4:
            seen.add(c)
            found.append(Entity(name=name, type="CODE", canonical=c))
    for m in _SNAKE_RE.finditer(text):
        name = m.group()
        c = name.lower()
        if c not in seen:
            seen.add(c)
            found.append(Entity(name=name, type="CODE", canonical=c))
    return found


def _is_meaningful(name: str) -> bool:
    """Filter out noise: too short, all digits, single-char, pure punctuation."""
    stripped = name.strip()
    if len(stripped) < 2:
        return False
    if stripped.isdigit():
        return False
    if re.match(r'^[\W_]+$', stripped):
        return False
    # Very common English words that shouldn't be entities
    _STOP = {
        "the", "and", "for", "are", "was", "with", "from", "this", "that",
        "have", "has", "had", "not", "but", "all", "use", "can", "will",
        "its", "our", "into", "also", "been", "more", "when", "then",
        "they", "them", "their", "there", "these", "which",
    }
    if stripped.lower() in _STOP:
        return False
    return True


def _extract_relations_rules(
    text: str,
    entities: list[Entity],
    memory_id: str,
) -> list[EntityRelation]:
    """Rule-based relation extraction via verb pattern matching."""
    # Build a lookup from any word in an entity name → entity id
    name_to_id: dict[str, str] = {}
    for e in entities:
        name_to_id[e.canonical] = e.id
        for part in e.name.lower().split():
            if len(part) >= 3:
                name_to_id.setdefault(part, e.id)

    seen_rels: set[tuple] = set()
    relations: list[EntityRelation] = []

    for pattern, rel_type, conf in _RELATION_PATTERNS:
        for m in pattern.finditer(text):
            a = m.group(1).strip().lower().split()[-1]  # last word
            b = m.group(2).strip().lower().split()[0]   # first word
            from_id = name_to_id.get(a)
            to_id   = name_to_id.get(b)
            if from_id and to_id and from_id != to_id:
                key = (from_id, rel_type, to_id)
                if key not in seen_rels:
                    seen_rels.add(key)
                    relations.append(EntityRelation(
                        from_id=from_id,
                        relation=rel_type,
                        to_id=to_id,
                        confidence=conf,
                        memory_id=memory_id,
                    ))

    return relations


# ── Graph queries (operate on a sqlite3 connection) ───────────────────────────

def store_entities(
    conn: Any,  # sqlite3.Connection
    entities: list[Entity],
    memory_id: str,
) -> None:
    """Persist entities and entity_links for a stored memory."""
    now = time.time()
    for e in entities:
        # Upsert: increment mention_count if the entity already exists
        existing = conn.execute(
            "SELECT id FROM entities WHERE canonical = ?", (e.canonical,)
        ).fetchone()
        if existing:
            eid = existing[0]
            conn.execute(
                "UPDATE entities SET mention_count = mention_count + 1, updated_at = ? WHERE id = ?",
                (now, eid),
            )
        else:
            eid = e.id
            conn.execute(
                "INSERT INTO entities(id, name, type, canonical, mention_count, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (eid, e.name, e.type, e.canonical, now, now),
            )
        # Link entity → memory (IGNORE if already linked)
        conn.execute(
            "INSERT OR IGNORE INTO entity_links(entity_id, memory_id, created_at) VALUES (?, ?, ?)",
            (eid, memory_id, now),
        )


def store_relations(
    conn: Any,  # sqlite3.Connection
    relations: list[EntityRelation],
    entity_canonical_to_id: dict[str, str],
) -> None:
    """Persist entity relations."""
    now = time.time()
    for rel in relations:
        conn.execute(
            "INSERT OR IGNORE INTO entity_relations"
            "(from_id, relation, to_id, confidence, memory_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (rel.from_id, rel.relation, rel.to_id, rel.confidence, rel.memory_id, now),
        )


def query_entity_graph(
    conn: Any,
    entity_name: str | None = None,
    depth: int = 1,
    limit: int = 100,
) -> dict[str, Any]:
    """
    Return the entity graph as a dict of nodes + edges.

    If *entity_name* is given, return the subgraph centred on that entity
    up to *depth* hops away.  If None, return the full graph (up to *limit*
    entities).

    Return shape
    ------------
    {
      "nodes": [{"id": str, "name": str, "type": str, "mentions": int}, …],
      "edges": [{"from": str, "to": str, "relation": str, "confidence": float}, …],
    }
    """
    if entity_name is not None:
        canonical = entity_name.lower().strip()
        seed = conn.execute(
            "SELECT id FROM entities WHERE canonical = ? OR name LIKE ?",
            (canonical, f"%{entity_name}%"),
        ).fetchone()
        if seed is None:
            return {"nodes": [], "edges": []}
        seed_id = seed[0]

        # BFS up to *depth* hops
        visited: set[str] = {seed_id}
        frontier: set[str] = {seed_id}
        all_edge_rows: list = []
        for _ in range(depth):
            if not frontier:
                break
            placeholders = ",".join("?" * len(frontier))
            edge_rows = conn.execute(
                f"SELECT from_id, to_id, relation, confidence FROM entity_relations "
                f"WHERE from_id IN ({placeholders}) OR to_id IN ({placeholders})",
                list(frontier) + list(frontier),
            ).fetchall()
            all_edge_rows.extend(edge_rows)
            new_frontier: set[str] = set()
            for fr, to, *_ in edge_rows:
                if fr not in visited:
                    visited.add(fr)
                    new_frontier.add(fr)
                if to not in visited:
                    visited.add(to)
                    new_frontier.add(to)
            frontier = new_frontier

        node_ids = visited
    else:
        # Full graph
        rows = conn.execute(
            "SELECT id FROM entities ORDER BY mention_count DESC LIMIT ?", (limit,)
        ).fetchall()
        node_ids = {r[0] for r in rows}
        placeholders = ",".join("?" * len(node_ids)) if node_ids else "''"
        all_edge_rows = conn.execute(
            f"SELECT from_id, to_id, relation, confidence FROM entity_relations "
            f"WHERE from_id IN ({placeholders}) AND to_id IN ({placeholders})",
            list(node_ids) + list(node_ids),
        ).fetchall() if node_ids else []

    # Fetch node details
    if node_ids:
        placeholders = ",".join("?" * len(node_ids))
        node_rows = conn.execute(
            f"SELECT id, name, type, mention_count FROM entities WHERE id IN ({placeholders})",
            list(node_ids),
        ).fetchall()
    else:
        node_rows = []

    nodes = [{"id": r[0], "name": r[1], "type": r[2], "mentions": r[3]} for r in node_rows]
    edges = [{"from": r[0], "to": r[1], "relation": r[2], "confidence": round(r[3], 2)}
             for r in all_edge_rows]

    return {"nodes": nodes, "edges": edges}


def find_memories_by_entity(
    conn: Any,
    entity_name: str,
    k: int = 20,
) -> list[dict[str, Any]]:
    """Return memories linked to the named entity."""
    canonical = entity_name.lower().strip()
    entity_row = conn.execute(
        "SELECT id FROM entities WHERE canonical = ? OR name LIKE ?",
        (canonical, f"%{entity_name}%"),
    ).fetchone()
    if entity_row is None:
        return []
    eid = entity_row[0]
    rows = conn.execute(
        "SELECT m.id, m.text, m.tier, m.created_at, m.metadata_json "
        "FROM entity_links el "
        "JOIN memories m ON m.id = el.memory_id "
        "WHERE el.entity_id = ? "
        "ORDER BY m.created_at DESC LIMIT ?",
        (eid, k),
    ).fetchall()
    import json
    return [
        {
            "id": r[0],
            "text": r[1],
            "tier": r[2],
            "created_at": r[3],
            "metadata": json.loads(r[4] or "{}"),
        }
        for r in rows
    ]


def list_entities(
    conn: Any,
    entity_type: str | None = None,
    min_mentions: int = 1,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return entities sorted by mention count."""
    where_clauses = ["mention_count >= ?"]
    params: list[Any] = [min_mentions]
    if entity_type:
        where_clauses.append("type = ?")
        params.append(entity_type.upper())
    where = " AND ".join(where_clauses)
    rows = conn.execute(
        f"SELECT id, name, type, canonical, mention_count, created_at "
        f"FROM entities WHERE {where} "
        f"ORDER BY mention_count DESC LIMIT ?",
        params + [limit],
    ).fetchall()
    return [
        {"id": r[0], "name": r[1], "type": r[2], "canonical": r[3],
         "mentions": r[4], "created_at": r[5]}
        for r in rows
    ]
