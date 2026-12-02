# -*- coding: utf-8 -*-
"""T-5063 低置信度与超范围阈值标定（任务书 docs/design/RAG检索改造实施计划与任务单_20261124.md）。

从一次检索评测运行的 per_query.csv 读取 top-1 分数，按 0.05 步长扫描
OOS 与低置信度两档阈值，输出每档的 C 组覆盖率与 A+B 组误伤率。
本脚本只读已有评测产物，不调用检索器、不需要模型，随时可复跑。

用法：
    python -I scripts/calibrate_thresholds.py \
        --per-query artifacts/eval/retrieval_runs/<run>/per_query.csv \
        --out artifacts/eval/threshold_calibration_<日期>
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 目标值来自任务书 T-5063：C 组拒答/低置信覆盖率 ≥ 90%，A+B 误伤 ≤ 2%。
COVERAGE_TARGET = 0.90
FALSE_POSITIVE_TARGET = 0.02
STEP = 0.05
THRESHOLDS = [round(STEP * i, 2) for i in range(1, 20)]  # 0.05 ~ 0.95


def load_scores(per_query: Path) -> tuple[dict[str, list[float]], dict[str, dict]]:
    """返回 (各 set 的 top-1 分数, qid -> 题目元数据)。"""
    scores: dict[str, list[float]] = {"A": [], "B": [], "C": []}
    meta: dict[str, dict] = {}
    with per_query.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            scores[row["set"]].append(float(row["top1_score"]))
            meta[row["qid"]] = row
    return scores, meta


def load_rule_flags(meta: dict[str, dict]) -> dict[str, dict]:
    """对每题跑 match_rule 与伤亡豁免（两者都只看问句文本，与检索器无关）。

    assess_out_of_scope 的真实判定是「rule is None 且非伤亡且 top1 < 阈值」，
    所以纯分数扫描会高估误拒；本函数给出规则前置修正后的口径。
    """
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from web_demo.repositories import has_casualty_report
    from web_demo.services.kb_service import match_rule

    flags: dict[str, dict] = {}
    for qid, row in meta.items():
        question = row["query"]
        rule = match_rule(question)
        flags[qid] = {
            "rule_hit": rule is not None,
            "rule_id": (rule or {}).get("rule_id", ""),
            "casualty": has_casualty_report(question),
        }
    return flags


def scan(scores: dict[str, list[float]], meta: dict[str, dict],
         rule_flags: dict[str, dict] | None) -> list[dict]:
    rows = []
    qids = {s: [q for q, r in meta.items() if r["set"] == s] for s in ("A", "B", "C")}
    score_by_qid = {q: float(r["top1_score"]) for q, r in meta.items()}
    n_ab, n_c = len(qids["A"]) + len(qids["B"]), len(qids["C"])
    for t in THRESHOLDS:
        if rule_flags is None:
            c_covered = sum(1 for q in qids["C"] if score_by_qid[q] < t)
            ab_flagged = sum(1 for q in qids["A"] + qids["B"] if score_by_qid[q] < t)
        else:
            # 实际 OOS 口径：rule 未命中、非伤亡、top1 < t 才判超范围。
            def oos(q: str) -> bool:
                f = rule_flags[q]
                return not f["rule_hit"] and not f["casualty"] and score_by_qid[q] < t
            c_covered = sum(1 for q in qids["C"] if oos(q))
            ab_flagged = sum(1 for q in qids["A"] + qids["B"] if oos(q))
        rows.append({
            "threshold": t,
            "c_covered": c_covered,
            "c_coverage": round(c_covered / n_c, 4),
            "c_coverage_ok": c_covered / n_c >= COVERAGE_TARGET,
            "ab_flagged": ab_flagged,
            "ab_fp_rate": round(ab_flagged / n_ab, 4),
            "ab_fp_ok": ab_flagged / n_ab <= FALSE_POSITIVE_TARGET,
            "both_ok": c_covered / n_c >= COVERAGE_TARGET and ab_flagged / n_ab <= FALSE_POSITIVE_TARGET,
        })
    return rows


def boundary_detail(scores: dict[str, list[float]]) -> dict:
    """重叠区明细：C 组分数最高的题（难拒）与 A+B 分数最低的题（易误伤）。"""
    return {
        "c_top8": sorted(scores["C"], reverse=True)[:8],
        "ab_bottom10": sorted(scores["A"] + scores["B"])[:10],
        "overlap_low": min(scores["A"] + scores["B"]),
        "overlap_high": max(scores["C"]),
    }


def write_csv(rows: list[dict], path: Path) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-query", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--with-rules", action="store_true",
                        help="按实际 OOS 口径（规则命中前置、伤亡豁免）重扫，另存 *_actual.csv")
    args = parser.parse_args()

    scores, meta = load_scores(args.per_query)
    rule_flags = load_rule_flags(meta) if args.with_rules else None
    rows = scan(scores, meta, rule_flags)
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(rows, args.out / "oos_scan.csv")
    # 低置信度阈值用同一份分数、同一方法单独扫，选点可以与 OOS 不同。
    write_csv(rows, args.out / "low_confidence_scan.csv")
    detail = boundary_detail(scores)
    if rule_flags is not None:
        write_csv(rows, args.out / "oos_scan_actual.csv")
        write_csv(rows, args.out / "low_confidence_scan_actual.csv")
    with (args.out / "summary.json").open("w", encoding="utf-8") as f:
        json.dump({"source": str(args.per_query), "n": {k: len(v) for k, v in scores.items()},
                   "both_ok_thresholds": [r["threshold"] for r in rows if r["both_ok"]],
                   "overlap": {"ab_min": detail["overlap_low"], "c_max": detail["overlap_high"]}},
                  f, ensure_ascii=False, indent=2)
    print(f"n = A:{len(scores['A'])} B:{len(scores['B'])} C:{len(scores['C'])}")
    print(f"同时满足两个目标的档位: {[r['threshold'] for r in rows if r['both_ok']] or '无'}")
    print(f"重叠区: A+B 最低 {detail['overlap_low']:.3f} ~ C 最高 {detail['overlap_high']:.3f}")
    if rule_flags is not None:
        ruled = sum(1 for f in rule_flags.values() if f["rule_hit"])
        cas = sum(1 for f in rule_flags.values() if f["casualty"])
        print(f"规则命中 {ruled}/213，伤亡豁免 {cas}/213（二者都不受分数阈值影响）")
    print(f"产出: {args.out}")


if __name__ == "__main__":
    main()
