from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from libs import rag_index


FIELDS = ("title", "question", "answer")


def _rows() -> list[dict[str, str]]:
    return [
        {"id": "kb-a", "title": "酸稀释", "question": "如何稀释酸", "answer": "将酸缓慢加入水中。"},
        {"id": "kb-b", "title": "低温设备", "question": "液氮罐压力", "answer": "检查泄压与通风。"},
        {"id": "kb-c", "title": "人体工学", "question": "手腕疼痛", "answer": "暂停操作并调整姿势。"},
    ]


class StubModel:
    def __init__(self, vectors: list[list[float]] | None = None) -> None:
        self.max_seq_length = 512
        self.calls = 0
        self.vectors = vectors or [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]

    def encode(self, texts, **kwargs):
        self.calls += 1
        if len(texts) == 1:
            text = texts[0]
            if "低温" in text or "液氮" in text:
                result = [[0.0, 1.0]]
            elif "手腕" in text:
                result = [[1.0, 1.0]]
            else:
                result = [[1.0, 0.0]]
        else:
            result = self.vectors[: len(texts)]
        return np.asarray(result, dtype=np.float32)


def test_build_index_writes_embeddings_ids_and_manifest(tmp_path, monkeypatch):
    model = StubModel()
    monkeypatch.setattr(rag_index, "get_model", lambda: model)

    index_dir = tmp_path / "index"
    result = rag_index.build_index(_rows(), index_dir, fields=FIELDS)

    assert result["embeddings"].shape == (3, 2)
    assert result["ids"] == ["kb-a", "kb-b", "kb-c"]
    assert np.allclose(np.linalg.norm(result["embeddings"], axis=1), 1.0)
    manifest = json.loads((index_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["count"] == 3
    assert manifest["fields"] == list(FIELDS)
    assert manifest["model_name"] == "BAAI/bge-m3"
    assert manifest["max_seq_length"] == 512
    assert manifest["build_time_seconds"] >= 0
    assert manifest["built_at"]
    assert not list(tmp_path.glob(".index.tmp-*"))


def test_doc_text_truncates_answer_and_honors_fields(monkeypatch):
    row = {"title": "标题", "question": "问题", "answer": "x" * 500, "id": "x"}
    assert rag_index.doc_text(row, ("question", "answer")) == "问题\n" + ("x" * 400)
    monkeypatch.setenv("RAG_DOC_FIELDS", "title,answer")
    assert rag_index.doc_text(row) == "标题\n" + ("x" * 400)


def test_doc_text_supports_bounded_field_aliases():
    row = {
        "title": "标题",
        "question": "问题",
        "answer": "a" * 500,
        "steps": "s" * 300,
        "id": "x",
    }
    assert rag_index.doc_text(row, "title,question,answer400,steps200") == (
        "标题\n问题\n" + ("a" * 400) + "\n" + ("s" * 200)
    )


def test_load_index_rejects_kb_sha_mismatch(tmp_path, monkeypatch):
    model = StubModel()
    monkeypatch.setattr(rag_index, "get_model", lambda: model)
    kb = tmp_path / "kb.csv"
    kb.write_text("id,title,question,answer\na,T,Q,A\n", encoding="utf-8")
    rows = [{"id": "a", "title": "T", "question": "Q", "answer": "A"}]
    index_dir = tmp_path / "index"
    rag_index.build_index(rows, index_dir, kb_path=kb, fields=FIELDS)
    kb.write_text("id,title,question,answer\na,T,Q,changed\n", encoding="utf-8")
    assert rag_index.load_index(index_dir, kb) is None


def test_failed_rebuild_keeps_old_index(tmp_path, monkeypatch):
    model = StubModel()
    monkeypatch.setattr(rag_index, "get_model", lambda: model)
    index_dir = tmp_path / "index"
    rag_index.build_index(_rows(), index_dir, fields=FIELDS)
    old = np.load(index_dir / "embeddings.npy").copy()

    class FailingModel(StubModel):
        def encode(self, texts, **kwargs):
            raise RuntimeError("encoding failed")

    monkeypatch.setattr(rag_index, "get_model", lambda: FailingModel())
    try:
        rag_index.build_index(_rows(), index_dir, fields=FIELDS)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected build failure")
    assert np.array_equal(np.load(index_dir / "embeddings.npy"), old)
    assert not list(tmp_path.glob(".index.tmp-*"))


def test_search_returns_ids_in_descending_score_order(tmp_path, monkeypatch):
    monkeypatch.setattr(rag_index, "get_model", lambda: StubModel())
    index = rag_index.build_index(_rows(), tmp_path / "index", fields=FIELDS)
    results = rag_index.search("液氮罐压力", index, 2)
    assert results[0] == ("kb-b", 1.0)
    assert results[1][0] == "kb-c"
    assert 0.70 < results[1][1] < 0.71


def test_get_model_is_singleton_under_concurrent_calls(monkeypatch):
    calls = 0
    lock = threading.Lock()

    class SlowModel:
        def __init__(self, *args, **kwargs):
            nonlocal calls
            with lock:
                calls += 1
            time.sleep(0.02)

    monkeypatch.setattr(rag_index, "SentenceTransformer", SlowModel)
    monkeypatch.setattr(rag_index, "_model", None)
    monkeypatch.setattr(rag_index, "ST_AVAILABLE", True)
    results: list[object] = []
    threads = [threading.Thread(target=lambda: results.append(rag_index.get_model())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=1)
        assert not thread.is_alive()
    assert calls == 1
    assert len({id(item) for item in results}) == 1


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self) -> dict:
        return self._payload


def test_embedding_provider_prefers_explicit_setting(monkeypatch):
    for name in ("EMBEDDING_PROVIDER", "SILICONFLOW_API_KEY", "EMBEDDING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert rag_index.embedding_provider() == "local"
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test")
    assert rag_index.embedding_provider() == "api"
    monkeypatch.setenv("EMBEDDING_PROVIDER", "local")
    assert rag_index.embedding_provider() == "local"
    monkeypatch.setenv("EMBEDDING_PROVIDER", "bogus")
    with pytest.raises(ValueError):
        rag_index.embedding_provider()


def test_embed_query_calls_api_and_normalises(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "api")
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test")
    captured: dict = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.update(url=url, headers=headers, json=json, timeout=timeout)
        return _FakeResponse(payload={"data": [{"embedding": [3.0, 4.0]}]})

    monkeypatch.setattr(rag_index.requests, "post", fake_post)
    vector = rag_index.embed_query("液氮")
    assert captured["url"].endswith("/embeddings")
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert captured["json"]["model"] == "BAAI/bge-m3"
    assert captured["json"]["input"] == ["液氮"]
    assert np.allclose(vector, [0.6, 0.8])


def test_embed_query_surfaces_api_errors(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "api")
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test")
    monkeypatch.setattr(rag_index.requests, "post", lambda *args, **kwargs: _FakeResponse(status_code=503, text="busy"))
    with pytest.raises(RuntimeError):
        rag_index.embed_query("液氮")


def test_embed_query_requires_key_for_api(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "api")
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("EMBEDDING_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        rag_index.embed_query("液氮")


def test_search_uses_embed_query_instead_of_local_model(monkeypatch):
    def fail():
        raise AssertionError("local model must not be used when the API provider is active")

    monkeypatch.setattr(rag_index, "get_model", fail)
    monkeypatch.setattr(rag_index, "embed_query", lambda question: np.asarray([0.0, 1.0], dtype=np.float32))
    index = {
        "embeddings": np.asarray([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
        "ids": ["kb-a", "kb-b"],
        "manifest": {},
    }
    results = rag_index.search("任意问题", index, 2)
    assert [kb_id for kb_id, _score in results] == ["kb-b", "kb-a"]
    assert results[0][1] == pytest.approx(1.0)

