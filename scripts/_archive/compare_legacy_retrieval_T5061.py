"""Compare this branch's legacy top-4 with ``master`` over the full KB."""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path("D:/Grammar/python/python.exe")


def questions() -> list[str]:
    with (ROOT / "knowledge_base_curated.csv").open(encoding="utf-8-sig", newline="") as handle:
        return [row.get("question", "") for row in csv.DictReader(handle)]


def run_current(items: list[str]) -> list[list[tuple[str, float]]]:
    sys.path.insert(0, str(ROOT))
    os.environ["LABSAFE_RETRIEVER"] = "legacy"
    os.environ["ENABLE_EMBEDDING"] = "0"
    from web_demo.services.kb_service import retrieve_citations

    return [[(item.kb_id, item.score) for item in retrieve_citations(question, top_k=4)] for question in items]


def run_master(items: list[str]) -> list[list[tuple[str, float]]]:
    helper = """
import json
from web_demo.services.kb_service import retrieve_citations
items = json.load(open('questions.json', encoding='utf-8'))
print(json.dumps([[(item.kb_id, item.score) for item in retrieve_citations(q, top_k=4)] for q in items], ensure_ascii=False))
"""
    with tempfile.TemporaryDirectory(prefix="legacy-compare-", dir=ROOT / "scripts" / "_archive") as temp_name:
        temp = Path(temp_name)
        archive = subprocess.run(
            ["git", "archive", "master", "web_demo", "libs", "knowledge_base_curated.csv", "safety_rules.yaml"],
            cwd=ROOT,
            check=True,
            stdout=subprocess.PIPE,
        ).stdout
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            tar.extractall(temp)
        (temp / "questions.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "LABSAFE_RETRIEVER": "legacy", "ENABLE_EMBEDDING": "0"}
        result = subprocess.run([str(PYTHON), "-c", helper], cwd=temp, env=env, check=True, capture_output=True, text=True)
        return json.loads(result.stdout)


def main() -> int:
    items = questions()
    current = run_current(items)
    baseline = run_master(items)
    exact = 0
    tie_only = 0
    changed = []
    for index, (before, after) in enumerate(zip(baseline, current)):
        if before == after:
            exact += 1
            continue
        before_ids = [item[0] for item in before]
        after_ids = [item[0] for item in after]
        score_delta = max(
            [abs(float(left[1]) - float(right[1])) for left, right in zip(before, after)] or [0.0]
        )
        # A boundary entry may change when a floating-point tie is traversed in
        # another set order; identical score vectors are the permitted tie swap.
        if score_delta < 1e-9:
            tie_only += 1
        else:
            changed.append({"row": index + 1, "before": before, "after": after})
    print(json.dumps({
        "questions": len(items),
        "exact_top4": exact,
        "tie_only_top4": tie_only,
        "material_top4_diffs": len(changed),
        "first_material_diffs": changed[:5],
    }, ensure_ascii=False, indent=2))
    return 0 if not changed else 1


if __name__ == "__main__":
    raise SystemExit(main())
