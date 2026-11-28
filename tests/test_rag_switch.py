from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

from web_demo.models import Citation
from web_demo.services import answer_service, kb_service
from libs import embedding_utils, rag_index


def _row(kb_id: str, title: str = "酸稀释") -> dict[str, str | set[str]]:
    return {
        "id": kb_id,
        "title": title,
        "question": "如何安全操作",
        "source_title": "测试来源",
        "source_org": "测试机构",
        "source_url": "https://example.test/source",
        "risk_level": "medium",
        "category": "化学品",
        "subcategory": "操作",
        "hazard_types": "酸",
        "answer": "将酸缓慢加入水中。",
        "steps": "佩戴护目镜",
        "forbidden": "禁止将水倒入酸中",
        "emergency": "停止操作并报告",
        "first_aid": "用大量清水冲洗",
        "ppe": "护目镜",
        "tags": "酸,稀释",
        "title_tokens": {"酸稀释"},
        "tag_tokens": {"酸", "稀释"},
        "body_tokens": {"安全", "操作"},
        "all_tokens": {"酸稀释", "酸", "稀释", "安全", "操作"},
    }


def _legacy_rows() -> list[dict[str, str | set[str]]]:
    return [_row("kb-a"), _row("kb-b", "低温设备")]


def _stub_index() -> dict[str, object]:
    return {
        "ids": ["kb-a", "kb-b"],
        "embeddings": np.asarray([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
        "manifest": {"count": 2},
    }


def test_default_retriever_is_legacy(monkeypatch):
    monkeypatch.delenv("LABSAFE_RETRIEVER", raising=False)
    monkeypatch.setattr(kb_service, "get_kb_entries", _legacy_rows)
    citations = kb_service.retrieve_citations("酸稀释", top_k=1)
    assert citations and citations[0].kb_id == "kb-a"
    assert kb_service.current_retriever() == "legacy"


def test_hybrid_returns_cosine_scores_and_complete_citation(monkeypatch, tmp_path):
    monkeypatch.setenv("LABSAFE_RETRIEVER", "hybrid")
    monkeypatch.setenv("RAG_TOP_N", "2")
    index_dir = tmp_path / "index"
    index_dir.mkdir()
    (index_dir / "manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RAG_INDEX_DIR", str(index_dir))
    monkeypatch.setattr(kb_service, "get_kb_entries", _legacy_rows)
    monkeypatch.setattr(kb_service.rag_index, "load_index", lambda *_args: _stub_index())
    monkeypatch.setattr(
        kb_service.rag_index,
        "search",
        lambda *_args, **_kwargs: [("kb-b", 0.91), ("kb-a", 0.42)],
    )

    citations = kb_service.retrieve_citations("酸稀释", top_k=2)
    assert kb_service.current_retriever() == "hybrid"
    assert [item.kb_id for item in citations] == ["kb-b", "kb-a"]
    assert all(0.0 <= item.score <= 1.0 for item in citations)
    assert set(citations[0].model_dump()) == set(Citation.model_fields)


def test_hybrid_missing_index_falls_back_to_legacy(monkeypatch, tmp_path):
    monkeypatch.setenv("LABSAFE_RETRIEVER", "hybrid")
    monkeypatch.setenv("RAG_INDEX_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(kb_service, "get_kb_entries", _legacy_rows)
    monkeypatch.setattr(kb_service.rag_index, "load_index", lambda *_args: None)
    citations = kb_service.retrieve_citations("酸稀释", top_k=1)
    assert citations and kb_service.current_retriever() == "legacy"


def test_hybrid_stale_index_falls_back_to_legacy(monkeypatch, tmp_path):
    monkeypatch.setenv("LABSAFE_RETRIEVER", "hybrid")
    index_dir = tmp_path / "stale"
    index_dir.mkdir()
    (index_dir / "manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RAG_INDEX_DIR", str(index_dir))
    monkeypatch.setattr(kb_service, "get_kb_entries", _legacy_rows)
    monkeypatch.setattr(kb_service.rag_index, "load_index", lambda *_args: None)
    citations = kb_service.retrieve_citations("酸稀释", top_k=1)
    assert citations and kb_service.current_retriever() == "legacy"


def test_hybrid_model_error_falls_back_to_legacy(monkeypatch, tmp_path):
    monkeypatch.setenv("LABSAFE_RETRIEVER", "hybrid")
    index_dir = tmp_path / "index"
    index_dir.mkdir()
    (index_dir / "manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RAG_INDEX_DIR", str(index_dir))
    monkeypatch.setattr(kb_service, "get_kb_entries", _legacy_rows)
    monkeypatch.setattr(kb_service.rag_index, "load_index", lambda *_args: _stub_index())

    def fail(*_args, **_kwargs):
        raise RuntimeError("stub model failed")

    monkeypatch.setattr(kb_service.rag_index, "search", fail)
    citations = kb_service.retrieve_citations("酸稀释", top_k=1)
    assert citations and kb_service.current_retriever() == "legacy"


def test_hybrid_casualty_question_is_not_out_of_scope(monkeypatch, tmp_path):
    monkeypatch.setenv("LABSAFE_RETRIEVER", "hybrid")
    index_dir = tmp_path / "index"
    index_dir.mkdir()
    (index_dir / "manifest.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RAG_INDEX_DIR", str(index_dir))
    monkeypatch.setattr(kb_service, "get_kb_entries", _legacy_rows)
    monkeypatch.setattr(kb_service.rag_index, "load_index", lambda *_args: _stub_index())
    monkeypatch.setattr(kb_service.rag_index, "search", lambda *_args, **_kwargs: [("kb-a", 0.2)])
    citations = kb_service.retrieve_citations("同事昏迷不醒", top_k=1)
    is_oos, reason = answer_service.assess_out_of_scope(None, citations, "同事昏迷不醒")
    assert kb_service.current_retriever() == "hybrid"
    assert not is_oos
    assert reason == "casualty_report_never_out_of_scope"


def test_semantic_search_does_not_deadlock_on_first_build(monkeypatch, tmp_path):
    class StubModel:
        def encode(self, texts, **_kwargs):
            return np.ones((len(texts), 2), dtype=np.float32)

    monkeypatch.setenv("ENABLE_EMBEDDING", "1")
    monkeypatch.setattr(embedding_utils, "ST_AVAILABLE", True)
    monkeypatch.setattr(embedding_utils, "EMBEDDING_BACKEND", "sentence-transformers")
    monkeypatch.setattr(embedding_utils, "_get_model", lambda: StubModel())
    monkeypatch.setattr(embedding_utils, "_load_cached_index", lambda *_args: None)
    monkeypatch.setattr(embedding_utils, "_save_cached_index", lambda *_args: None)
    embedding_utils._index_states.clear()

    result: list[object] = []

    def run() -> None:
        result.append(
            embedding_utils.semantic_search(
                query="酸稀释",
                entries=[_row("kb-a")],
                texts=["酸稀释\n如何安全操作"],
                cache_dir=tmp_path / "embedding",
                kb_file_mtime=1.0,
                top_k=1,
            )
        )

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "semantic_search deadlocked on first index build"
    assert result and result[0] is not None
