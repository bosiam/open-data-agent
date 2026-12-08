"""Hybrid Semantic Vector + BM25 RRF Retriever for oda-hub (table-level only).

Default zero-dependency implementation uses:
- HashEmbeddingAdapter (EmbeddingPort): deterministic CJK 2-gram + ASCII feature-hashing vectors
- InMemoryVectorIndex (VectorIndexPort): cosine similarity with strict `allowed_ids` pre-filtering
- Okapi BM25 + Reciprocal Rank Fusion (RRF, k=60)

To switch to pgvector, Qdrant, or Milvus in production, inject custom `EmbeddingPort` and
`VectorIndexPort` implementations into `HybridRrfRetriever` with zero changes to `oda-agent`.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Any

from oda_core.models import MergedTableCatalog
from oda_core.ports import EmbeddingPort, VectorIndexPort

_ASCII_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize_bilingual(text: str) -> list[str]:
    """Tokenize mixed English/Chinese text into ASCII words + CJK 2-grams (zero external deps)."""
    low = text.lower()
    tokens: list[str] = []
    for word in _ASCII_WORD_RE.findall(low):
        if len(word) >= 2:
            tokens.append(word)
            if "_" in word:
                tokens.extend(part for part in word.split("_") if len(part) >= 2)
    for run in _CJK_RUN_RE.findall(low):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class HashEmbeddingAdapter:
    """Zero-dependency deterministic dense embedder implementing EmbeddingPort."""

    def __init__(self, dim: int = 128) -> None:
        self.dim = dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            tokens = tokenize_bilingual(text)
            for tok in tokens:
                digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "little") % self.dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0:
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors


class InMemoryVectorIndex:
    """In-memory cosine vector index implementing VectorIndexPort with whitelist enforcement."""

    def __init__(self) -> None:
        self._vectors: dict[str, list[float]] = {}
        self._texts: dict[str, str] = {}
        self._metadata: dict[str, dict[str, Any]] = {}

    def upsert(
        self,
        doc_id: str,
        text: str,
        vector: list[float],
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._vectors[doc_id] = vector
        self._texts[doc_id] = text
        self._metadata[doc_id] = dict(metadata or {})

    def search(
        self,
        query_vector: list[float],
        top_k: int = 5,
        allowed_ids: set[str] | None = None,
    ) -> list[tuple[str, float]]:
        scored: list[tuple[str, float]] = []
        for doc_id, vec in self._vectors.items():
            if allowed_ids is not None and doc_id not in allowed_ids:
                continue
            sim = sum(a * b for a, b in zip(query_vector, vec, strict=False))
            if sim >= 0.15:
                scored.append((doc_id, sim))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


class HybridRrfRetriever:
    """Combines Okapi BM25 + VectorIndexPort cosine search via Reciprocal Rank Fusion (RRF)."""

    def __init__(
        self,
        embedder: EmbeddingPort | None = None,
        vector_index: VectorIndexPort | None = None,
        rrf_k: int = 60,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
    ) -> None:
        self.embedder: EmbeddingPort = embedder or HashEmbeddingAdapter()
        self.vector_index: VectorIndexPort = vector_index or InMemoryVectorIndex()
        self.rrf_k = rrf_k
        self.bm25_k1 = bm25_k1
        self.bm25_b = bm25_b
        self._indexed_docs: dict[str, str] = {}

    @staticmethod
    def _build_table_document(tbl: MergedTableCatalog) -> str:
        """Build table-level document text (intentionally excludes column names per §2.3)."""
        bare_name = tbl.urn.split(".")[-1]
        parts = [tbl.urn, bare_name, tbl.domain, tbl.business_desc, *tbl.business_alias]
        return " ".join(p for p in parts if p)

    def sync_tables(self, tables: list[MergedTableCatalog]) -> None:
        """Incrementally upsert changed table documents into the VectorIndexPort."""
        to_upsert: list[tuple[str, str, dict[str, Any]]] = []
        for tbl in tables:
            doc_text = self._build_table_document(tbl)
            if self._indexed_docs.get(tbl.urn) != doc_text:
                to_upsert.append((tbl.urn, doc_text, {"domain": tbl.domain}))
        if not to_upsert:
            return
        vectors = self.embedder.embed([text for _, text, _ in to_upsert])
        for (doc_id, doc_text, meta), vec in zip(to_upsert, vectors, strict=False):
            self.vector_index.upsert(doc_id=doc_id, text=doc_text, vector=vec, metadata=meta)
            self._indexed_docs[doc_id] = doc_text

    def _bm25_search(
        self,
        query: str,
        docs: dict[str, str],
        top_k: int,
    ) -> list[tuple[str, float]]:
        q_tokens = tokenize_bilingual(query)
        if not q_tokens or not docs:
            return []

        doc_tokens = {doc_id: tokenize_bilingual(text) for doc_id, text in docs.items()}
        n_docs = len(doc_tokens)
        avgdl = sum(len(toks) for toks in doc_tokens.values()) / max(n_docs, 1)

        df: Counter[str] = Counter()
        for toks in doc_tokens.values():
            for tok in set(toks):
                df[tok] += 1

        scores: list[tuple[str, float]] = []
        for doc_id, toks in doc_tokens.items():
            tf = Counter(toks)
            dl = len(toks)
            score = 0.0
            for qt in q_tokens:
                freq = tf.get(qt, 0)
                if freq == 0:
                    continue
                idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                denom = freq + self.bm25_k1 * (1.0 - self.bm25_b + self.bm25_b * dl / max(avgdl, 1))
                score += idf * (freq * (self.bm25_k1 + 1.0) / denom)
            if score > 0.0:
                scores.append((doc_id, score))

        scores.sort(key=lambda item: item[1], reverse=True)
        return scores[:top_k]

    def search_tables(
        self,
        query: str,
        allowed_tables: list[MergedTableCatalog],
        top_k: int = 5,
        domain_hint: str | None = None,
    ) -> list[MergedTableCatalog]:
        """Search active/non-blacklisted tables via BM25 + Vector RRF fusion."""
        if not allowed_tables:
            return []
        # Exact URN / bare table-name match takes highest priority (precision over fuzzy recall)
        q_low = query.lower()
        exact = [
            t
            for t in allowed_tables
            if t.urn.lower() in q_low or t.urn.split(".")[-1].lower() in q_low
        ]
        if exact:
            return exact[:top_k]

        self.sync_tables(allowed_tables)

        table_by_urn = {t.urn: t for t in allowed_tables}
        allowed_ids = set(table_by_urn)
        active_docs = {t.urn: self._indexed_docs[t.urn] for t in allowed_tables}

        bm25_hits = self._bm25_search(query, active_docs, top_k=max(top_k * 2, 10))
        q_vec = self.embedder.embed([query])[0]
        vec_hits = self.vector_index.search(
            q_vec, top_k=max(top_k * 2, 10), allowed_ids=allowed_ids
        )

        rrf_scores: dict[str, float] = {}
        for rank, (doc_id, _) in enumerate(bm25_hits, start=1):
            rrf_scores[doc_id] = rrf_scores.get(doc_id, 0.0) + 1.0 / (self.rrf_k + rank)
        for rank, (doc_id, _) in enumerate(vec_hits, start=1):
            rrf_scores[doc_id] = rrf_scores.get(doc_id, 0.0) + 1.0 / (self.rrf_k + rank)

        if domain_hint:
            for urn, tbl in table_by_urn.items():
                if tbl.domain == domain_hint:
                    rrf_scores[urn] = rrf_scores.get(urn, 0.0) + 0.005

        ranked_urns = sorted(rrf_scores, key=lambda u: rrf_scores[u], reverse=True)[:top_k]
        return [table_by_urn[u] for u in ranked_urns if u in table_by_urn]
