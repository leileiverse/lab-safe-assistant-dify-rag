#!/usr/bin/env python3
"""Read-only heuristic scan for empty-shell knowledge-base records.

The scanner never edits the knowledge base.  It scores the text fields that are
shown to the retriever and emits the rules which contributed to each score.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_THRESHOLD = 7
BODY_FIELDS = (
    "answer",
    "steps",
    "ppe",
    "forbidden",
    "disposal",
    "first_aid",
    "emergency",
    "legal_notes",
)
SAMPLE_BODY_FIELDS = ("src_answer", "src_steps")


@dataclass(frozen=True)
class ScanResult:
    score: int
    rules: list[str]
    effective_chars: int


def compact(value: object) -> str:
    return str(value or "").strip()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def body_text(row: Mapping[str, object], fields: Sequence[str] = BODY_FIELDS) -> str:
    return "\n".join(compact(row.get(field)) for field in fields if compact(row.get(field)))


def effective_chars(text: str) -> int:
    return len(re.findall(r"[\w\u3400-\u9fff]", text, flags=re.UNICODE))


def _ratio(pattern: str, text: str) -> float:
    total = max(effective_chars(text), 1)
    return len(re.findall(pattern, text, flags=re.IGNORECASE | re.UNICODE)) / total


def scan_text(text: str, *, title: str = "") -> ScanResult:
    """Return a deterministic score and explainable rule names for *text*."""
    text = compact(text)
    lowered = text.casefold()
    rules: list[str] = []
    score = 0
    chars = effective_chars(text)

    def add(name: str, points: int) -> None:
        nonlocal score
        if name not in rules:
            rules.append(name)
            score += points

    if chars < 80:
        add("effective_text_short", 3)
    elif chars < 160:
        add("effective_text_brief", 2)

    if re.search(r"table\s+of\s+contents|\bcontents\b|目录|目录页|章节目录|目录片段", lowered):
        add("toc_marker", 4)
    if re.search(r"acknowledg|致谢|without whom|sincerely appreciated|significant contribution", lowered):
        add("acknowledgment_marker", 4)
    if re.search(r"\breferences?\b|参考文献|\bet\s+al\.?\b|doi:\s*10\.", lowered):
        add("reference_marker", 4)
    if re.search(r"disclaimer|免责声明|terms\s+of\s+use|copyright\s+notice", lowered):
        add("disclaimer_marker", 3)

    page_hits = re.findall(r"(?:\.{4,}|…{2,}|-{4,})\s*\d{1,4}\b", text)
    if len(page_hits) >= 2 or _ratio(r"(?:\.{4,}|…{2,}|-{4,})\s*\d{1,4}\b", text) > 0.015:
        add("page_number_heavy", 3)

    url_hits = re.findall(r"https?://\S+|www\.\S+", text, flags=re.IGNORECASE)
    if len(url_hits) >= 2 or _ratio(r"https?://\S+|www\.\S+", text) > 0.01:
        add("link_heavy", 3)

    phone_hits = re.findall(r"(?:\+?\d[\d ()-]{7,}\d)", text)
    if len(phone_hits) >= 2:
        add("phone_number_heavy", 2)

    lines = [line.strip() for line in re.split(r"[\n;|]+", text) if line.strip()]
    listish = [line for line in lines if re.match(r"^(?:[-*•·]|\d+[.)])\s*", line)]
    if len(listish) >= 5 and len(listish) / max(len(lines), 1) >= 0.55:
        add("list_fragment_heavy", 3)

    menu_tokens = (
        "overview",
        "new labs",
        "site map",
        "research safety",
        "occupational health",
        "laboratory workers",
        "safety coordinators",
        "biosafety & biosecurity",
        "select agents",
        "guidance documents",
    )
    menu_count = sum(token in lowered for token in menu_tokens)
    if menu_count >= 4:
        add("navigation_menu_heavy", 7)

    name_like = re.findall(r"\b(?:Drs?\.?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\b", text)
    if len(name_like) >= 5 and not re.search(r"\b(wear|use|keep|store|dispose|emergency|hazard|safety)\b", lowered):
        add("person_or_org_list", 3)

    chemical_bullets = re.findall(r"(?:^|[•·])\s*[A-Z][A-Za-z0-9()/-]{2,}(?:\s+[A-Za-z][A-Za-z0-9()/-]+){0,3}", text)
    action_words = len(re.findall(r"\b(keep|follow|store|use|wear|avoid|work|dispose|ventilat|protect|spill|contact)\w*\b", lowered))
    if len(chemical_bullets) >= 6 and action_words < len(chemical_bullets):
        add("chemical_name_list", 4)
    if len(chemical_bullets) >= 10 and action_words <= 6:
        add("standalone_chemical_list", 3)

    if re.search(r"\b(?:town hall|meeting|conference|webinar|event)\b", lowered) and re.search(r"\b(?:20\d{2}|january|february|march|april|may|june|july|august|september|october|november|december)\b", lowered):
        add("event_notice", 3)

    if re.search(r"\b(?:laboratory safety involves|providing support,? in the form of|the purpose of this meeting)\b", lowered):
        add("generic_intro_or_notice", 7)

    if re.search(r"\b(?:section|appendix)\b", title.casefold()) and re.match(r"^\s*\d{1,4}\s+", text):
        add("chapter_opening_fragment", 7)

    if re.search(r"\b\d{3,4}\s+(?:introduction|contents|scope|purpose)\b", lowered) and chars < 260:
        add("page_heading_fragment", 3)

    if chars < 500 and re.search(r"(?:\.{4,}|…{2,})", text):
        add("truncated_fragment", 7)

    if re.search(r"^\s*products?\b", lowered) and "•" in text:
        add("product_list", 7)

    # A single short body with no actionable verbs is usually a stub even when
    # it has no distinctive marker.
    if chars < 240 and len(re.findall(r"\b(?:wear|use|keep|store|dispose|avoid|must|shall|should|if|when)\w*\b", lowered)) < 2:
        add("low_actionability", 2)

    return ScanResult(score=score, rules=rules, effective_chars=chars)


def source_group(kb_id: str) -> str:
    return "EXT" if compact(kb_id).upper().startswith("EXT-") else "KB"


def classify_sample_rows(rows: Iterable[Mapping[str, str]], *, fields: Sequence[str]) -> list[tuple[str, ScanResult]]:
    return [(compact(row.get("source_kb_id") or row.get("id")), scan_text(body_text(row, fields), title=compact(row.get("src_title") or row.get("title")))) for row in rows]


def calibrate(
    known_junk: Iterable[tuple],
    normal: Iterable[tuple],
    *, threshold: int = DEFAULT_THRESHOLD,
) -> dict[str, float | int]:
    junk = list(known_junk)
    good = list(normal)
    def hit(item: tuple) -> bool:
        text = item[1]
        title = item[3] if len(item) > 3 else ""
        return scan_text(text, title=title).score >= threshold

    junk_hits = sum(hit(item) for item in junk)
    false_hits = sum(hit(item) for item in good)
    return {
        "known_junk": len(junk),
        "normal": len(good),
        "junk_hits": junk_hits,
        "normal_false_positives": false_hits,
        "recall": junk_hits / len(junk) if junk else 0.0,
        "false_positive_rate": false_hits / len(good) if good else 0.0,
    }


def deterministic_calibration(sample_rows: list[dict[str, str]], *, seed: int = 5067) -> dict[str, object]:
    junk = [row for row in sample_rows if compact(row.get("note")).startswith("junk_source")]
    normal = [row for row in sample_rows if not compact(row.get("note")).startswith("junk_source")]
    rng = random.Random(seed)
    chosen = rng.sample(normal, min(20, len(normal)))
    metric = calibrate(
        [(compact(row.get("source_kb_id")), body_text(row, SAMPLE_BODY_FIELDS), True, compact(row.get("src_title"))) for row in junk],
        [(compact(row.get("source_kb_id")), body_text(row, SAMPLE_BODY_FIELDS), False, compact(row.get("src_title"))) for row in chosen],
    )
    metric["seed"] = seed
    metric["normal_ids"] = [compact(row.get("source_kb_id")) for row in chosen]
    metric["junk_ids"] = [compact(row.get("source_kb_id")) for row in junk]
    return metric


def candidate_rows(rows: list[dict[str, str]], *, threshold: int = DEFAULT_THRESHOLD) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    for row in rows:
        result = scan_text(body_text(row), title=compact(row.get("title")))
        if result.score >= threshold:
            output.append({"row": row, "result": result})
    return output


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only heuristic scan for empty-shell KB rows")
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    parser.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    parser.add_argument("--json", action="store_true", help="Emit candidate details as JSON")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = Path(args.repo_root).resolve()
    rows = read_csv(root / "knowledge_base_curated.csv")
    samples = read_csv(root / "artifacts/eval/retrieval_gold_v1/b_sample.csv")
    candidates = candidate_rows(rows, threshold=args.threshold)
    calibration = deterministic_calibration(samples)
    payload = {
        "row_count": len(rows),
        "threshold": args.threshold,
        "candidate_count": len(candidates),
        "calibration": calibration,
        "candidates": [
            {
                "id": item["row"].get("id", ""),
                "title": item["row"].get("title", ""),
                "source_group": source_group(item["row"].get("id", "")),
                "score": item["result"].score,
                "rules": item["result"].rules,
                "effective_chars": item["result"].effective_chars,
            }
            for item in candidates
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({k: v for k, v in payload.items() if k != "candidates"}, ensure_ascii=False, indent=2))
        for item in payload["candidates"]:
            print(f"{item['id']}\t{item['score']}\t{','.join(item['rules'])}\t{item['title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
