"""Build and verify the local dense RAG index."""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.kb_schema import KB_HEADERS
from libs.rag_index import DEFAULT_DOC_FIELDS, build_index, default_index_dir, load_index


KB_PATH = ROOT / "knowledge_base_curated.csv"


def read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    if tuple(headers) != KB_HEADERS:
        raise ValueError(f"KB headers do not match libs.kb_schema.KB_HEADERS: {headers}")
    return headers, rows


def _fields(value: str | None) -> tuple[str, ...]:
    if value is None:
        value = os.getenv("RAG_DOC_FIELDS")
    if value is None:
        return DEFAULT_DOC_FIELDS
    return tuple(item.strip() for item in value.split(",") if item.strip())


def command_build(args: argparse.Namespace) -> int:
    kb_path = Path(args.kb).resolve()
    _, rows = read_rows(kb_path)
    index = build_index(
        rows,
        Path(args.out).resolve(),
        model_name=args.model,
        fields=_fields(args.fields),
        max_seq_length=args.max_seq_length,
        batch_size=args.batch_size,
        kb_path=kb_path,
    )
    print(json.dumps(index["manifest"], ensure_ascii=False, indent=2))
    return 0


def command_verify(args: argparse.Namespace) -> int:
    kb_path = Path(args.kb).resolve()
    index_dir = Path(args.out).resolve()
    _, rows = read_rows(kb_path)
    expected_ids = [str(row["id"]) for row in rows]
    try:
        index = load_index(index_dir, kb_path)
    except Exception as exc:  # defensive CLI boundary
        print(f"[FAIL] unable to load index: {exc}")
        return 1
    if index is None:
        print("[FAIL] index manifest is stale, missing, or corrupt")
        return 1
    actual_ids = [str(item) for item in index["ids"]]
    manifest = index["manifest"]
    checks = {
        "count": int(manifest.get("count", -1)) == len(rows),
        "ids": actual_ids == expected_ids,
        "embedding_rows": int(index["embeddings"].shape[0]) == len(rows),
    }
    rng = random.Random(0)
    sample_ids = rng.sample(expected_ids, min(5, len(expected_ids)))
    checks["sample_ids"] = all(item in actual_ids for item in sample_ids)
    print(f"sampled kb_id: {', '.join(sample_ids)}")
    print(f"manifest sha256: {manifest.get('kb_sha256')}")
    for name, passed in checks.items():
        print(f"{name}: {'OK' if passed else 'FAIL'}")
    if not all(checks.values()):
        return 1
    print(f"[OK] verified {len(rows)} rows; ids and manifest sha256 match {kb_path.name}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build", help="encode the complete KB")
    build.add_argument("--fields", default=None, help="comma-separated document fields")
    # The public build_index API keeps its 512/32 defaults.  These CLI defaults
    # are tuned for the documented CPU-only runtime so the full KB stays below
    # the 15-minute acceptance budget on this host.
    build.add_argument("--max-seq-length", type=int, default=256)
    build.add_argument("--batch-size", type=int, default=8)
    build.add_argument("--out", default=str(default_index_dir()))
    build.add_argument("--kb", default=str(KB_PATH))
    build.add_argument("--model", default="BAAI/bge-m3")
    build.set_defaults(handler=command_build)
    verify = subparsers.add_parser("verify", help="validate ids, row count and KB sha256")
    verify.add_argument("--out", default=str(default_index_dir()))
    verify.add_argument("--kb", default=str(KB_PATH))
    verify.set_defaults(handler=command_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"[FAIL] {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

