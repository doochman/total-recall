"""
benchmarks/bench_beir.py — BEIR Evaluation: Total Recall vs Published Baselines
=================================================================================
Evaluates Total Recall's RFT-based retrieval on the BEIR benchmark suite,
starting with NFCorpus (~3,600 docs, 323 queries) — the standard small BEIR
dataset used for rapid prototyping.

Metric: NDCG@10 (the canonical BEIR metric).

Published baselines (from BEIR leaderboard, Thakur et al. 2021):
  BM25          : NFCorpus 0.325
  DPR           : NFCorpus 0.189   (dense retrieval hurts on NFCorpus)
  SBERT (MSMARCO-distilbert): NFCorpus 0.305
  ANCE          : NFCorpus 0.237
  sentence-t5   : NFCorpus 0.336 (SOTA dense)

NFCorpus is notoriously hard for dense retrievers because queries are
short medical keywords but documents are full abstracts — the lexical
gap hurts BM25 less than it hurts dense.

This script:
  1. Downloads NFCorpus via HuggingFace datasets (~10 MB)
  2. Encodes all docs + queries with all-MiniLM-L6-v2 (zero-padded to DIM=512)
  3. Retrieves top-100 per query using:
     (a) Exact cosine scan (brute-force, our ceiling)
     (b) IVF-RFT-K (K=2, depth=1 — best from bench_ivf_rft_v2)
  4. Evaluates NDCG@10 and Recall@100 with pytrec_eval
  5. Prints comparison table vs published numbers

Note: we use all-MiniLM-L6-v2 (a general-purpose model, not fine-tuned on
BEIR). Domain-specific fine-tuning would improve scores but is not the point
here — the point is whether IVF-RFT recall tracks exact scan.
"""

from __future__ import annotations

import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

import numpy as np
import pytrec_eval

_HERE = Path(__file__).parent.parent
if (_HERE / "src").exists():
    sys.path.insert(0, str(_HERE / "src"))

from total_recall._core import Sieves, rft
from total_recall.embedders import NeuralEmbedder

# ── Configuration ──────────────────────────────────────────────────────────

DATASET_NAME  = "BeIR/nfcorpus"   # HuggingFace dataset ID
Q_PERIODS     = 200                # Ramanujan basis size
K_PERIODS     = 2                  # top-K periods per embedding (IVF-RFT-K)
DEPTH         = 1                  # harmonic expansion depth
K_NN          = 100                # retrieve top-100 (BEIR standard)
NDCG_CUT      = 10                 # NDCG@10 (BEIR canonical metric)
RECALL_CUT    = 100                # Recall@100
BATCH         = 64                 # encoding batch size

# Published BEIR baselines for NFCorpus (Thakur et al. 2021, Table 3)
PUBLISHED_BASELINES = {
    "BM25":          0.325,
    "DPR":           0.189,
    "SBERT-distilbert": 0.305,
    "ANCE":          0.237,
    "sentence-T5":   0.336,
}

_sv = Sieves(Q_PERIODS)

# ── Period utilities ────────────────────────────────────────────────────────

def top_k_periods(emb: np.ndarray, k: int = K_PERIODS) -> List[int]:
    F   = rft(emb.astype(np.float64), Q_PERIODS, _sv)
    mag = np.abs(F[1:])
    top = np.argpartition(mag, -k)[-k:]
    top = top[np.argsort(mag[top])[::-1]]
    return [int(q) + 1 for q in top]


def harmonics(q: int, depth: int) -> Set[int]:
    result: Set[int] = {q}
    if depth == 0:
        return result
    for d in range(2, q):
        if q % d == 0:
            result.add(d)
    for m in range(2 * q, Q_PERIODS + 1, q):
        result.add(m)
    return result

# ── IVF-RFT-K Index ─────────────────────────────────────────────────────────

class IVFRFTBeirIndex:
    def __init__(self, k_periods: int = K_PERIODS,
                 harmonic_depth: int = DEPTH) -> None:
        self.k_periods      = k_periods
        self.harmonic_depth = harmonic_depth
        self.buckets: Dict[int, List[int]] = defaultdict(list)
        self.doc_ids: List[str]            = []
        self.embeddings: List[np.ndarray]  = []

    def add_batch(self, doc_ids: List[str],
                  embeddings: np.ndarray) -> None:
        for i, (did, emb) in enumerate(zip(doc_ids, embeddings)):
            idx = len(self.doc_ids)
            self.doc_ids.append(did)
            self.embeddings.append(emb)
            for p in top_k_periods(emb, k=self.k_periods):
                self.buckets[p].append(idx)

    def search_ivf(self, query_emb: np.ndarray,
                   k: int = K_NN) -> Tuple[List[str], List[float], int]:
        qperiods = top_k_periods(query_emb, k=self.k_periods)
        probe_ks: Set[int] = set()
        for p in qperiods:
            probe_ks |= harmonics(p, self.harmonic_depth)
        candidates: Set[int] = set()
        for bk in probe_ks:
            candidates.update(self.buckets.get(bk, []))
        if not candidates:
            return [], [], 0
        clist = list(candidates)
        embs  = np.array([self.embeddings[i] for i in clist], dtype=np.float32)
        sims  = self._cos_batch(query_emb, embs)
        top   = np.argpartition(sims, -min(k, len(sims)))[-k:]
        top   = top[np.argsort(sims[top])[::-1]]
        return (
            [self.doc_ids[clist[i]] for i in top],
            [float(sims[i]) for i in top],
            len(candidates),
        )

    def search_exact(self, query_emb: np.ndarray,
                     k: int = K_NN) -> Tuple[List[str], List[float]]:
        embs = np.array(self.embeddings, dtype=np.float32)
        sims = self._cos_batch(query_emb, embs)
        top  = np.argpartition(sims, -k)[-k:]
        top  = top[np.argsort(sims[top])[::-1]]
        return [self.doc_ids[i] for i in top], [float(sims[i]) for i in top]

    @staticmethod
    def _cos_batch(q: np.ndarray, matrix: np.ndarray) -> np.ndarray:
        qn = q / (np.linalg.norm(q) + 1e-12)
        mn = matrix / (np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-12)
        return (mn @ qn).astype(np.float64)

    def bucket_stats(self) -> Dict[str, float]:
        sizes = [len(v) for v in self.buckets.values()]
        return {
            "n_buckets":  len(sizes),
            "avg_size":   float(np.mean(sizes)) if sizes else 0.0,
            "max_size":   max(sizes) if sizes else 0,
        }

# ── Encoding helpers ─────────────────────────────────────────────────────────

def encode_texts(embedder: NeuralEmbedder, texts: List[str],
                 batch: int = BATCH) -> np.ndarray:
    """Encode a list of texts in batches; return float32 array."""
    out = []
    for i in range(0, len(texts), batch):
        chunk = texts[i:i + batch]
        embs  = [embedder.embed(t) for t in chunk]
        out.extend(embs)
        if (i // batch) % 10 == 0:
            print(f"    encoded {min(i + batch, len(texts)):>5}/{len(texts)}",
                  end="\r", flush=True)
    print()
    return np.array(out, dtype=np.float32)

# ── BEIR data loading ─────────────────────────────────────────────────────────

def load_nfcorpus():
    """
    Load NFCorpus from HuggingFace BeIR/nfcorpus.

    Returns:
      corpus  : {doc_id: {"title": ..., "text": ...}}
      queries : {query_id: query_text}
      qrels   : {query_id: {doc_id: relevance_int}}
    """
    from datasets import load_dataset

    print("  Loading NFCorpus corpus...")
    corpus_ds = load_dataset(DATASET_NAME, "corpus", split="corpus")
    corpus = {
        row["_id"]: {"title": row.get("title", ""),
                     "text":  row.get("text", "")}
        for row in corpus_ds
    }

    print("  Loading NFCorpus queries (test split)...")
    query_ds = load_dataset(DATASET_NAME, "queries", split="queries")
    queries = {row["_id"]: row["text"] for row in query_ds}

    print("  Loading NFCorpus qrels (test split)...")
    # BEIR qrels are in a separate HuggingFace dataset
    qrel_ds = load_dataset("BeIR/nfcorpus-qrels", split="test")
    qrels: Dict[str, Dict[str, int]] = defaultdict(dict)
    for row in qrel_ds:
        qrels[row["query-id"]][row["corpus-id"]] = int(row["score"])

    # Keep only queries that have qrels
    queries = {qid: txt for qid, txt in queries.items() if qid in qrels}
    print(f"  Corpus: {len(corpus):,} docs | "
          f"Queries: {len(queries):,} | "
          f"Qrel queries: {len(qrels):,}")
    return corpus, queries, dict(qrels)

# ── pytrec_eval wrapper ───────────────────────────────────────────────────────

def compute_ndcg(qrels: Dict[str, Dict[str, int]],
                 run:   Dict[str, Dict[str, float]],
                 cut:   int = NDCG_CUT) -> float:
    """Return mean NDCG@cut over all queries in run that also have qrels."""
    evaluator = pytrec_eval.RelevanceEvaluator(
        qrels, {f"ndcg_cut_{cut}", f"recall_{RECALL_CUT}"})
    results = evaluator.evaluate(run)
    ndcgs   = [v[f"ndcg_cut_{cut}"]  for v in results.values()]
    recalls = [v[f"recall_{RECALL_CUT}"] for v in results.values()]
    return float(np.mean(ndcgs)), float(np.mean(recalls))

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("BEIR Evaluation: Total Recall on NFCorpus")
    print("=" * 70)

    # 1. Load data
    print("\n[1] Loading NFCorpus...")
    corpus, queries, qrels = load_nfcorpus()

    # 2. Encode
    print("\n[2] Encoding corpus + queries with all-MiniLM-L6-v2 (DIM=512)...")
    embedder = NeuralEmbedder()

    doc_ids   = list(corpus.keys())
    doc_texts = [f"{corpus[d]['title']} {corpus[d]['text']}".strip()
                 for d in doc_ids]
    print(f"  Encoding {len(doc_texts):,} documents...")
    t0 = time.perf_counter()
    doc_embs = encode_texts(embedder, doc_texts)
    enc_docs_s = time.perf_counter() - t0
    print(f"  ✓ Documents encoded in {enc_docs_s:.1f}s  shape={doc_embs.shape}")

    query_ids   = list(queries.keys())
    query_texts = [queries[qid] for qid in query_ids]
    print(f"  Encoding {len(query_texts):,} queries...")
    t0 = time.perf_counter()
    query_embs = encode_texts(embedder, query_texts)
    enc_q_s = time.perf_counter() - t0
    print(f"  ✓ Queries encoded in {enc_q_s:.1f}s  shape={query_embs.shape}")

    # 3. Build IVF-RFT index
    print(f"\n[3] Building IVF-RFT-{K_PERIODS} index...")
    t0 = time.perf_counter()
    idx = IVFRFTBeirIndex(k_periods=K_PERIODS, harmonic_depth=DEPTH)
    idx.add_batch(doc_ids, doc_embs)
    build_s = time.perf_counter() - t0
    stats = idx.bucket_stats()
    print(f"  Build time    : {build_s:.2f}s")
    print(f"  Buckets       : {stats['n_buckets']:,}")
    print(f"  Avg bucket sz : {stats['avg_size']:.1f}")
    print(f"  Max bucket sz : {stats['max_size']:,}")
    N = len(doc_ids)
    print(f"  Expected probe: {stats['avg_size']:.0f} / {N} "
          f"= {stats['avg_size']/N*100:.1f}% per query")

    # 4. Retrieve with both methods
    print(f"\n[4] Retrieving top-{K_NN} for {len(query_ids):,} queries...")
    run_exact: Dict[str, Dict[str, float]] = {}
    run_ivf:   Dict[str, Dict[str, float]] = {}
    probe_pcts, ivf_lats, bf_lats = [], [], []

    for i, (qid, qemb) in enumerate(zip(query_ids, query_embs)):
        if i % 50 == 0:
            print(f"  query {i:>4}/{len(query_ids)}", end="\r", flush=True)

        # Exact
        t1 = time.perf_counter()
        edids, esims = idx.search_exact(qemb)
        bf_lats.append((time.perf_counter() - t1) * 1000)
        run_exact[qid] = {did: s for did, s in zip(edids, esims)}

        # IVF-RFT
        t1 = time.perf_counter()
        idids, isims, n_probed = idx.search_ivf(qemb)
        ivf_lats.append((time.perf_counter() - t1) * 1000)
        run_ivf[qid] = {did: s for did, s in zip(idids, isims)}
        probe_pcts.append(n_probed / N * 100)

    print(f"  ✓ Retrieval complete")

    # 5. Evaluate
    print("\n[5] Computing NDCG@10 and Recall@100...")
    ndcg_exact,   rec_exact   = compute_ndcg(qrels, run_exact)
    ndcg_ivf,     rec_ivf     = compute_ndcg(qrels, run_ivf)

    avg_probe  = float(np.mean(probe_pcts))
    avg_ivf_ms = float(np.mean(ivf_lats))
    avg_bf_ms  = float(np.mean(bf_lats))
    speedup    = avg_bf_ms / avg_ivf_ms if avg_ivf_ms > 0 else 0.0

    # ── Results ─────────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("RESULTS — NFCorpus")
    print("=" * 70)
    print(f"\n{'Method':<28}  {'NDCG@10':>8}  {'Recall@100':>10}  "
          f"{'Probe%':>7}  {'Lat(ms)':>8}")
    print("-" * 70)

    # Published baselines
    for name, ndcg in PUBLISHED_BASELINES.items():
        print(f"  {name:<26}  {ndcg:>8.3f}  {'—':>10}  {'—':>7}  {'—':>8}")

    print("-" * 70)
    print(f"  {'Total Recall (Exact)':26}  {ndcg_exact:>8.3f}  "
          f"{rec_exact:>10.3f}  {'100.0%':>7}  {avg_bf_ms:>8.1f}")
    print(f"  {'Total Recall (IVF-RFT-K2)':26}  {ndcg_ivf:>8.3f}  "
          f"{rec_ivf:>10.3f}  {avg_probe:>6.1f}%  {avg_ivf_ms:>8.1f}")
    print(f"  {'  (IVF-RFT speedup)':26}  {'':>8}  "
          f"{'':>10}  {'':>7}  {speedup:>7.1f}×")

    print("\n" + "=" * 70)
    print("Key takeaways:")

    ivf_pct_of_exact = ndcg_ivf / ndcg_exact * 100 if ndcg_exact > 0 else 0
    print(f"  • IVF-RFT achieves {ndcg_ivf:.3f} NDCG@10 "
          f"({ivf_pct_of_exact:.0f}% of exact scan)")
    print(f"  • Exact scan: {ndcg_exact:.3f} NDCG@10  "
          f"({'above' if ndcg_exact > PUBLISHED_BASELINES['DPR'] else 'below'} "
          f"DPR baseline of {PUBLISHED_BASELINES['DPR']:.3f})")
    print(f"  • IVF-RFT probes {avg_probe:.1f}% of corpus → {speedup:.1f}× "
          f"faster than exact scan")
    print(f"  • Gap to exact: {(1-ndcg_ivf/ndcg_exact)*100:.1f} pp NDCG@10")

    print("\nNote: all-MiniLM-L6-v2 is a general model, not fine-tuned for")
    print("NFCorpus medical domain. Domain-tuned models would improve scores.")
    print("The IVF-RFT vs exact-scan gap is the relevant comparison here.")


if __name__ == "__main__":
    main()
