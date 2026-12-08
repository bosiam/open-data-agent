"""L2 Contract Tests for HybridRrfRetriever (InMemory Vector + BM25 RRF) & VectorIndexPort SPI."""

from __future__ import annotations

from typing import Any

from oda_core.models import ColumnMeta, MergedTableCatalog
from oda_core.ports import EmbeddingPort, VectorIndexPort
from oda_hub.retriever import HashEmbeddingAdapter, HybridRrfRetriever, InMemoryVectorIndex


def _make_table(urn: str, domain: str, aliases: list[str], desc: str) -> MergedTableCatalog:
    return MergedTableCatalog(
        urn=urn,
        source_id="dw_demo",
        engine_dialect="sqlite",
        domain=domain,
        business_alias=aliases,
        business_desc=desc,
        columns=[ColumnMeta(name="id", data_type="BIGINT")],
    )


def test_spi_protocol_conformance_and_whitelist_filtering() -> None:
    embedder = HashEmbeddingAdapter(dim=64)
    index = InMemoryVectorIndex()
    assert isinstance(embedder, EmbeddingPort)
    assert isinstance(index, VectorIndexPort)

    vecs = embedder.embed(["仓储物流订单表", "机密黑名单用户表"])
    index.upsert("dw.logistics.orders", "仓储物流订单表", vecs[0])
    index.upsert("ods_raw.secret_users", "机密黑名单用户表", vecs[1])

    q_vec = embedder.embed(["机密黑名单用户"])[0]
    # Even though ods_raw.secret_users is indexed, allowed_ids blocks it before returning
    hits = index.search(q_vec, top_k=5, allowed_ids={"dw.logistics.orders"})
    assert all(doc_id != "ods_raw.secret_users" for doc_id, _ in hits)


def test_hybrid_rrf_ranks_rare_domain_terms_above_common_words() -> None:
    """With 12 tables all containing '明细', BM25+Vector RRF ranks '仓储物流' #1."""
    tables = [
        _make_table(f"dw.common.tbl_{i}", "common", [f"通用业务明细表{i}"], "General detail table")
        for i in range(10)
    ]
    tables.append(
        _make_table(
            "dw.supply.warehouse_ship",
            "supply_chain",
            ["仓储物流明细表", "发货跟踪"],
            "Warehouse logistics and shipping detail",
        )
    )
    tables.append(
        _make_table(
            "dw.finance.invoice_detail",
            "finance",
            ["财务发票明细表"],
            "Financial invoice detail records",
        )
    )

    retriever = HybridRrfRetriever()
    ranked = retriever.search_tables("帮我查一下仓储物流明细", tables, top_k=3)
    assert len(ranked) == 3
    assert ranked[0].urn == "dw.supply.warehouse_ship"


def test_custom_external_vector_index_adapter_is_pluggable() -> None:
    """Swapping InMemoryVectorIndex for an external VectorIndexPort requires 0 hub edits."""

    class SpyExternalVectorIndex:
        def __init__(self) -> None:
            self.upserted: list[str] = []
            self.search_calls = 0

        def upsert(
            self,
            doc_id: str,
            text: str,
            vector: list[float],
            metadata: dict[str, Any] | None = None,
        ) -> None:
            self.upserted.append(doc_id)

        def search(
            self,
            query_vector: list[float],
            top_k: int = 5,
            allowed_ids: set[str] | None = None,
        ) -> list[tuple[str, float]]:
            self.search_calls += 1
            if allowed_ids and "dw.target.t1" in allowed_ids:
                return [("dw.target.t1", 0.99)]
            return []

    ext_idx = SpyExternalVectorIndex()
    assert isinstance(ext_idx, VectorIndexPort)
    retriever = HybridRrfRetriever(vector_index=ext_idx)
    tables = [_make_table("dw.target.t1", "trade", ["目标表"], "Target table")]
    res = retriever.search_tables("目标表", tables, top_k=3)
    assert ext_idx.upserted == ["dw.target.t1"]
    assert ext_idx.search_calls == 1
    assert [t.urn for t in res] == ["dw.target.t1"]
