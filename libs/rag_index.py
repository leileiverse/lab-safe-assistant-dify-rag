"""进程内稠密向量 RAG 索引。

索引是三个普通文件（``embeddings.npy``、``ids.json``、``manifest.json``），
适合本项目约 2900 条知识的全量点积检索。写索引时先写同级临时目录，完成校验后
再切换目录；编码模型使用线程安全的懒加载单例。
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import requests

try:
    from sentence_transformers import SentenceTransformer

    ST_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only without optional dependency
    SentenceTransformer = None  # type: ignore[assignment]
    ST_AVAILABLE = False

from .kb_schema import KB_HEADERS

logger = logging.getLogger(__name__)

DEFAULT_MODEL_NAME = "BAAI/bge-m3"
DEFAULT_EMBEDDING_API_BASE = "https://api.siliconflow.cn/v1"
DEFAULT_EMBEDDING_API_MODEL = "BAAI/bge-m3"
DEFAULT_DOC_FIELDS: tuple[str, ...] = ("title", "question", "answer")
_FIELD_ALIASES: dict[str, tuple[str, int | None]] = {
    "answer400": ("answer", 400),
    "steps200": ("steps", 200),
}
_model: Any = None
_model_lock = threading.RLock()
_load_warning_lock = threading.Lock()
_load_warning_reasons: set[str] = set()


def _warn_load_once(reason: str, message: str, *args: object) -> None:
    with _load_warning_lock:
        if reason in _load_warning_reasons:
            return
        _load_warning_reasons.add(reason)
    logger.warning(message, *args)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def default_index_dir() -> Path:
    configured = os.getenv("RAG_INDEX_DIR")
    if configured:
        return Path(configured).expanduser()
    return _repo_root() / ".cache" / "rag_index"


def _parse_fields(fields: Sequence[str] | str | None) -> tuple[str, ...]:
    if fields is None:
        fields = os.getenv("RAG_DOC_FIELDS", "") or DEFAULT_DOC_FIELDS
    if isinstance(fields, str):
        parsed = tuple(item.strip() for item in fields.split(",") if item.strip())
    else:
        parsed = tuple(str(item).strip() for item in fields if str(item).strip())
    if not parsed:
        raise ValueError("RAG document fields cannot be empty")
    unknown = [field for field in parsed if field not in KB_HEADERS and field not in _FIELD_ALIASES]
    if unknown:
        raise ValueError(f"Unknown RAG document fields: {unknown}")
    return parsed


def doc_text(row: Mapping[str, Any], fields: Sequence[str] | str | None = None) -> str:
    """Compose the text encoded for one KB row.

    The answer field is capped at 400 characters, matching the retrieval evaluation
    corpus. Empty fields are retained as empty segments so field order remains stable.
    """

    selected = _parse_fields(fields)
    values: list[str] = []
    for field in selected:
        source_field, limit = _FIELD_ALIASES.get(field, (field, 400 if field == "answer" else None))
        value = "" if row.get(source_field) is None else str(row.get(source_field, ""))
        if limit is not None:
            value = value[:limit]
        values.append(value)
    return "\n".join(values)


def get_model() -> Any:
    """Return the process-wide SentenceTransformer, loading it at most once."""

    global _model
    if _model is not None:
        return _model
    if not ST_AVAILABLE or SentenceTransformer is None:
        raise RuntimeError("sentence-transformers is required to build or search a RAG index")
    # RLock deliberately guards the complete check-and-load sequence. This avoids the
    # non-reentrant-lock deadlock present in the legacy embedding_utils module.
    with _model_lock:
        if _model is None:
            model_name = os.getenv("RAG_MODEL_NAME", DEFAULT_MODEL_NAME)
            _model = SentenceTransformer(model_name, device=os.getenv("RAG_DEVICE", "cpu"))
        return _model


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _count_csv_rows(path: Path) -> int:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def _resolve_kb_path(kb_path: Path | str | None) -> Path | None:
    if kb_path is not None:
        return Path(kb_path).resolve()
    candidate = _repo_root() / "knowledge_base_curated.csv"
    return candidate if candidate.exists() else None


def _fallback_rows_sha256(rows: list[Mapping[str, Any]]) -> str:
    payload = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _normalise_embeddings(embeddings: Any, expected_count: int) -> np.ndarray:
    matrix = np.asarray(embeddings, dtype=np.float32)
    if matrix.ndim == 1:
        matrix = matrix.reshape(1, -1)
    if matrix.ndim != 2 or matrix.shape[0] != expected_count:
        raise ValueError(f"model returned {matrix.shape} embeddings for {expected_count} rows")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise ValueError("model returned a zero embedding")
    return (matrix / norms).astype(np.float32, copy=False)


def _encode(
    model: Any,
    texts: list[str],
    batch_size: int,
    *,
    show_progress_bar: bool = True,
) -> np.ndarray:
    try:
        encoded = model.encode(
            texts,
            batch_size=batch_size,
            show_progress_bar=show_progress_bar,
            normalize_embeddings=True,
            convert_to_numpy=True,
        )
    except TypeError:
        # Small test doubles and compatible wrappers may not expose progress options.
        encoded = model.encode(texts, batch_size=batch_size, normalize_embeddings=True)
    return _normalise_embeddings(encoded, len(texts))


def _embedding_api_key() -> str:
    return (os.getenv("SILICONFLOW_API_KEY") or os.getenv("EMBEDDING_API_KEY") or "").strip()


def _embedding_api_timeout() -> float:
    try:
        return max(1.0, float(os.getenv("EMBEDDING_API_TIMEOUT", "10")))
    except (TypeError, ValueError):
        return 10.0


def embedding_provider() -> str:
    """Return ``"api"`` or ``"local"`` for query embeddings.

    ``EMBEDDING_PROVIDER`` wins when set. Otherwise an API key switches to the
    HTTP provider, so a GPU-less deployment can search a locally built index
    without torch. Index building still requires the local model.
    """

    configured = (os.getenv("EMBEDDING_PROVIDER") or "").strip().lower()
    if configured in {"api", "local"}:
        return configured
    if configured:
        raise ValueError(f"unknown EMBEDDING_PROVIDER: {configured}")
    return "api" if _embedding_api_key() else "local"


def embed_query(question: str) -> np.ndarray:
    """Embed one query with the configured provider, L2-normalised."""

    if embedding_provider() != "api":
        return _encode(get_model(), [question], 1, show_progress_bar=False)[0]

    api_key = _embedding_api_key()
    if not api_key:
        raise RuntimeError("EMBEDDING_PROVIDER=api but no SILICONFLOW_API_KEY/EMBEDDING_API_KEY is set")
    base = (os.getenv("EMBEDDING_API_BASE") or DEFAULT_EMBEDDING_API_BASE).rstrip("/")
    model = os.getenv("EMBEDDING_API_MODEL") or DEFAULT_EMBEDDING_API_MODEL
    response = requests.post(
        f"{base}/embeddings",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "input": [question], "encoding_format": "float"},
        timeout=_embedding_api_timeout(),
    )
    if response.status_code != 200:
        raise RuntimeError(f"embedding API returned HTTP {response.status_code}: {response.text[:200]}")
    try:
        vector = response.json()["data"][0]["embedding"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise RuntimeError(f"unexpected embedding API response: {response.text[:200]}") from exc
    return _normalise_embeddings([vector], 1)[0]


def build_index(
    rows: Iterable[Mapping[str, Any]],
    out_dir: Path | str,
    model_name: str = DEFAULT_MODEL_NAME,
    fields: Sequence[str] | str | None = None,
    max_seq_length: int = 512,
    batch_size: int = 32,
    kb_path: Path | str | None = None,
) -> dict[str, Any]:
    """Encode rows and atomically publish an index directory."""

    row_list = [dict(row) for row in rows]
    selected = _parse_fields(fields)
    ids = [str(row.get("id", "")) for row in row_list]
    if any(not item for item in ids):
        raise ValueError("every KB row must have a non-empty id")
    if len(set(ids)) != len(ids):
        raise ValueError("KB ids must be unique")
    if max_seq_length <= 0 or batch_size <= 0:
        raise ValueError("max_seq_length and batch_size must be positive")

    destination = Path(out_dir).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = destination.parent / f".{destination.name}.tmp-{uuid.uuid4().hex}"
    started = time.perf_counter()
    kb_file = _resolve_kb_path(kb_path)
    model = get_model()
    previous_max_length = getattr(model, "max_seq_length", None)
    if hasattr(model, "max_seq_length"):
        model.max_seq_length = max_seq_length
    try:
        texts = [doc_text(row, selected) for row in row_list]
        embeddings = _encode(model, texts, batch_size)
        if embeddings.shape[0] != len(ids):
            raise ValueError("embedding and id counts differ")
        temp_dir.mkdir(parents=True, exist_ok=False)
        np.save(temp_dir / "embeddings.npy", embeddings.astype(np.float32, copy=False))
        (temp_dir / "ids.json").write_text(json.dumps(ids, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        manifest = {
            "count": len(ids),
            "kb_sha256": _sha256_file(kb_file) if kb_file else _fallback_rows_sha256(row_list),
            "model_name": model_name,
            "fields": list(selected),
            "max_seq_length": max_seq_length,
            "build_time_seconds": round(time.perf_counter() - started, 6),
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        (temp_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # Load a normal ndarray before the directory move; a Windows memory map
        # keeps the temporary file open and prevents the rename.
        saved_embeddings = np.load(temp_dir / "embeddings.npy")
        saved_ids = json.loads((temp_dir / "ids.json").read_text(encoding="utf-8"))
        if saved_embeddings.shape[0] != len(ids) or len(saved_ids) != len(ids):
            raise ValueError("written index count validation failed")
        _publish_directory(temp_dir, destination)
        return {"embeddings": np.asarray(saved_embeddings), "ids": saved_ids, "manifest": manifest}
    except Exception:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    finally:
        if previous_max_length is not None and hasattr(model, "max_seq_length"):
            model.max_seq_length = previous_max_length


def _publish_directory(temp_dir: Path, destination: Path) -> None:
    backup: Path | None = None
    try:
        if destination.exists():
            backup = destination.parent / f".{destination.name}.old-{uuid.uuid4().hex}"
            _move_directory(destination, backup)
        _move_directory(temp_dir, destination)
    except Exception:
        if destination.exists() and destination != temp_dir:
            shutil.rmtree(destination, ignore_errors=True)
        if backup is not None and backup.exists() and not destination.exists():
            _move_directory(backup, destination)
        raise
    else:
        if backup is not None and backup.exists():
            shutil.rmtree(backup)


def _move_directory(source: Path, destination: Path) -> None:
    """Rename a directory, with a Windows fallback for directory replacement."""

    try:
        os.replace(source, destination)
    except PermissionError:
        # Windows' MoveFileEx rejects replacing a directory in some filesystem
        # configurations even when the destination does not exist. shutil.move
        # performs the equivalent same-volume directory move in that case.
        shutil.move(str(source), str(destination))


def load_index(index_dir: Path | str, kb_path: Path | str) -> dict[str, Any] | None:
    """Load an index, returning ``None`` and warning when it is stale or corrupt."""

    directory = Path(index_dir)
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        ids = json.loads((directory / "ids.json").read_text(encoding="utf-8"))
        embeddings = np.load(directory / "embeddings.npy")
        current_kb = Path(kb_path).resolve()
        current_count = _count_csv_rows(current_kb)
        current_sha = _sha256_file(current_kb)
        expected_count = int(manifest["count"])
        if expected_count != current_count or manifest.get("kb_sha256") != current_sha:
            _warn_load_once("stale", "RAG index is stale: index=%s kb=%s", directory, current_kb)
            return None
        if len(ids) != expected_count or embeddings.ndim != 2 or embeddings.shape[0] != expected_count:
            _warn_load_once("count", "RAG index count validation failed: %s", directory)
            return None
        return {"embeddings": np.asarray(embeddings, dtype=np.float32), "ids": [str(item) for item in ids], "manifest": manifest}
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        _warn_load_once("load", "Unable to load RAG index %s: %s", directory, exc)
        return None


def search(question: str, index: Mapping[str, Any], top_n: int) -> list[tuple[str, float]]:
    """Return ``(kb_id, cosine)`` pairs ordered by descending cosine score."""

    if top_n <= 0:
        return []
    embeddings = np.asarray(index["embeddings"], dtype=np.float32)
    ids = [str(item) for item in index["ids"]]
    if embeddings.ndim != 2 or embeddings.shape[0] != len(ids):
        raise ValueError("invalid RAG index shape")
    query_embedding = embed_query(question)

    scores = embeddings @ query_embedding
    order = np.argsort(-scores, kind="stable")[:top_n]
    return [(ids[int(position)], float(scores[int(position)])) for position in order]

