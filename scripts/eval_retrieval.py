"""Score a retriever against the retrieval gold set (ledger T-5058).

    python scripts/eval_retrieval.py --retriever legacy [--gold-dir DIR] [--tag NAME]

Metrics (relevance: grade 2 = directly answers, 1 = partially relevant):
  Hit@k    fraction of queries with >=1 grade-2 entry in the top k
           (the task sheet calls this "Recall@k"; Hit@4 is the main metric,
           matching DEFAULT_TOP_K=4)
  Recall@k fraction of a query's grade-2 entries found in the top k, averaged
  MRR@10   reciprocal rank of the first grade-2 entry
  nDCG@10  graded (2/1/0)
Group C (out-of-scope) has no relevant entries; for it we report the current
out-of-scope decision rate and the top-1 score distribution instead.

Outputs go to artifacts/eval/retrieval_runs/<date>_<tag>/.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import math
import statistics
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

# Legacy scoring sums floats while iterating a set of query tokens, so tie order
# depends on the per-process string-hash seed. Pin it so runs are reproducible.
if os.environ.get("PYTHONHASHSEED") != "0":
    import subprocess
    sys.exit(subprocess.call([sys.executable, *sys.argv], env={**os.environ, "PYTHONHASHSEED": "0"}))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

DEFAULT_GOLD = ROOT / "artifacts" / "eval" / "retrieval_gold_v1"
RUNS = ROOT / "artifacts" / "eval" / "retrieval_runs"
KS = (1, 4, 10)
DEPTH = 10
RRF_N, RRF_K, RERANK_N = 50, 60, 20


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


# ------------------------------------------------------------- retrievers
def make_retriever(name: str):
    """Return fn(query) -> list[(kb_id, score)] of length DEPTH."""
    if name == "legacy":
        from web_demo.services.kb_service import retrieve_citations

        def run(q: str):
            return [(c.kb_id, c.score) for c in retrieve_citations(q, top_k=DEPTH)]
        return run
    if name in ("bm25", "dense"):
        import numpy as np
        import build_retrieval_gold as g
        rows = g.kb_rows()
        if name == "bm25":
            bm = g.BM25([g.tokenize_zh(g.doc_text(r)) for r in rows])

            def run(q: str):
                return [(rows[i]["id"], 0.0) for i in bm.top(g.tokenize_zh(q), DEPTH)]
            return run
        model, emb = g.dense_index(rows)

        def run(q: str):
            v = model.encode([q], normalize_embeddings=True)[0]
            s = emb @ v
            order = np.argsort(-s)[:DEPTH]
            return [(rows[int(i)]["id"], float(s[int(i)])) for i in order]
        return run
    if name == "legacy_emb":
        # the never-evaluated in-process bge-m3 branch of retrieve_citations()
        os.environ["ENABLE_EMBEDDING"] = "1"
        from web_demo.services.kb_service import retrieve_citations

        def run(q: str):
            return [(c.kb_id, c.score) for c in retrieve_citations(q, top_k=DEPTH)]
        return run
    if name in ("fused", "fused_rerank"):
        # G0 (ledger T-5068): in-process dense + BM25, reciprocal-rank fusion,
        # optionally re-ranked by bge-reranker-v2-m3. Default params, no tuning.
        import numpy as np
        import build_retrieval_gold as g
        rows = g.kb_rows()
        bm = g.BM25([g.tokenize_zh(g.doc_text(r)) for r in rows])
        model, emb = g.dense_index(rows)
        reranker = None
        if name == "fused_rerank":
            from sentence_transformers import CrossEncoder
            reranker = CrossEncoder("BAAI/bge-reranker-v2-m3", device="cpu", max_length=512)
        rerank_text = [f"{r['title']} {r['question']} {r['answer'][:600]}" for r in rows]

        def run(q: str):
            v = model.encode([q], normalize_embeddings=True)[0]
            dense = [int(i) for i in np.argsort(-(emb @ v))[:RRF_N]]
            sparse = bm.top(g.tokenize_zh(q), RRF_N)
            fused: dict[int, float] = defaultdict(float)
            for lst in (dense, sparse):
                for rank, i in enumerate(lst):
                    fused[int(i)] += 1.0 / (RRF_K + rank + 1)
            order = sorted(fused, key=lambda i: (-fused[i], i))
            if reranker is None:
                return [(rows[i]["id"], fused[i]) for i in order[:DEPTH]]
            cand = order[:RERANK_N]
            sc = reranker.predict([(q, rerank_text[i]) for i in cand], activation_fn=None)
            sc = [1 / (1 + math.exp(-float(x))) for x in sc]
            best = sorted(zip(cand, sc), key=lambda t: (-t[1], t[0]))
            return [(rows[i]["id"], s) for i, s in best[:DEPTH]] +                    [(rows[i]["id"], 0.0) for i in order[RERANK_N:RERANK_N + max(0, DEPTH - len(best))]]
        return run
    if name == "hybrid":
        from web_demo.services.kb_service import retrieve_citations  # switched by LABSAFE_RETRIEVER

        def run(q: str):
            return [(c.kb_id, c.score) for c in retrieve_citations(q, top_k=DEPTH)]
        return run
    raise SystemExit(f"unknown retriever {name}")


def oos_decision(q: str, cites_scores: list[tuple[str, float]]) -> bool:
    """Current production out-of-scope decision, given legacy-style citations."""
    from web_demo.services.kb_service import match_rule
    from web_demo.services.answer_service import assess_out_of_scope
    from web_demo.models import Citation
    cites = [Citation(kb_id=k, title="", source_title="", source_org="", source_url="",
                      risk_level="", snippet="", score=s) for k, s in cites_scores]
    return assess_out_of_scope(match_rule(q), cites, q)[0]


# ---------------------------------------------------------------- metrics
def score_query(ranked: list[str], grades: dict[str, int]) -> dict[str, float]:
    rel2 = {k for k, g in grades.items() if g == 2}
    m: dict[str, float] = {}
    for k in KS:
        top = ranked[:k]
        m[f"hit@{k}"] = 1.0 if rel2 & set(top) else 0.0
        m[f"recall@{k}"] = len(rel2 & set(top)) / len(rel2) if rel2 else 0.0
    first = next((i for i, kb in enumerate(ranked[:DEPTH], 1) if kb in rel2), None)
    m["mrr@10"] = 1.0 / first if first else 0.0
    dcg = sum((2 ** grades.get(kb, 0) - 1) / math.log2(i + 1) for i, kb in enumerate(ranked[:DEPTH], 1))
    ideal = sorted(grades.values(), reverse=True)[:DEPTH]
    idcg = sum((2 ** g - 1) / math.log2(i + 1) for i, g in enumerate(ideal, 1))
    m["ndcg@10"] = dcg / idcg if idcg else 0.0
    m["first_rank"] = first or 0
    return m


def mean(rows: list[dict], key: str) -> float:
    return round(sum(r[key] for r in rows) / len(rows), 4) if rows else 0.0


METRIC_KEYS = ["hit@1", "hit@4", "hit@10", "recall@4", "mrr@10", "ndcg@10"]


def summarize(rows: list[dict]) -> dict:
    return {"n": len(rows), **{k: mean(rows, k) for k in METRIC_KEYS}}


def load_split(gold: Path) -> dict[str, str]:
    """Fixed tune/holdout split of group B, frozen in split_v1.csv.

    Stratified by (source_group, category): inside each stratum queries are
    ordered by sha1(qid) and alternately assigned, the first one to holdout.
    Deterministic and blind to retrieval results.
    """
    path = gold / "split_v1.csv"
    if not path.exists():
        import hashlib
        strata: dict[tuple[str, str], list[str]] = defaultdict(list)
        for q in read_csv(gold / "queries.csv"):
            if q["set"] == "B":
                strata[(q["source_group"], q["category"])].append(q["qid"])
        rows, flip = [], 0
        for key in sorted(strata):
            for qid in sorted(strata[key], key=lambda x: hashlib.sha1(x.encode()).hexdigest()):
                rows.append({"qid": qid, "split": "holdout" if flip % 2 == 0 else "tune"})
                flip += 1
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["qid", "split"])
            w.writeheader()
            w.writerows(rows)
    return {r["qid"]: r["split"] for r in read_csv(path)}


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return round(v[min(len(v) - 1, int(math.ceil(p * len(v))) - 1)], 1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--retriever", required=True, choices=["legacy", "legacy_emb", "bm25", "dense", "fused", "fused_rerank", "hybrid"])
    ap.add_argument("--gold-dir", default=str(DEFAULT_GOLD))
    ap.add_argument("--tag", default="")
    args = ap.parse_args()

    gold = Path(args.gold_dir)
    queries = read_csv(gold / "queries.csv")
    qrels: dict[str, dict[str, int]] = defaultdict(dict)
    for r in read_csv(gold / "qrels.csv"):
        qrels[r["qid"]][r["kb_id"]] = int(r["grade"])
    judged_pairs = {(r["qid"], r["kb_id"]) for r in read_csv(gold / "judged_pool.csv")}
    # pool backfill (施工细则 §4): entries a newer retriever brought into the top 4
    # that were never judged; judged with the same rubric, kept apart from the pool
    for f in sorted((gold / "judgements").glob("backfill_*.txt")):
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            p = line.strip().split("|", 3)
            if line.startswith("#") or len(p) < 3 or p[2].strip() not in ("0", "1", "2"):
                continue
            key = (p[0].strip(), p[1].strip())
            if key in judged_pairs:
                continue  # pool judgement wins
            judged_pairs.add(key)
            if p[2].strip() != "0":
                qrels[key[0]][key[1]] = int(p[2].strip())

    run = make_retriever(args.retriever)
    run("预热")  # load models / caches outside the timed loop
    per_query = []
    for q in queries:
        t0 = time.perf_counter()
        res = run(q["query"])
        ms = (time.perf_counter() - t0) * 1000
        ranked = [k for k, _ in res]
        row = {"qid": q["qid"], "set": q["set"], "category": q["category"],
               "source_group": q.get("source_group", ""), "query": q["query"],
               "latency_ms": round(ms, 1), "top1_score": round(res[0][1], 4) if res else 0.0,
               "top4": "|".join(ranked[:4]),
               "gold2": "|".join(k for k, g in qrels[q["qid"]].items() if g == 2)}
        if q["set"] in ("A", "B") and not q.get("note", "").startswith("no_grade2"):
            row.update(score_query(ranked, qrels[q["qid"]]))
            row["unjudged@4"] = sum((q["qid"], k) not in judged_pairs for k in ranked[:4])
        if args.retriever == "legacy":
            row["oos"] = int(oos_decision(q["query"], res[:4]))
        per_query.append(row)

    scored = [r for r in per_query if r["set"] in ("A", "B") and "hit@4" in r]
    metrics: dict = {"retriever": args.retriever, "gold_dir": str(gold.relative_to(ROOT)),
                     "date": date.today().isoformat(), "overall_AB": summarize(scored)}
    for s in ("A", "B"):
        metrics[f"set_{s}"] = summarize([r for r in scored if r["set"] == s])
    split = load_split(gold)
    half = lambda qid: split[qid]
    for h in ("tune", "holdout"):
        hb = [r for r in scored if r["set"] == "B" and half(r["qid"]) == h]
        metrics[f"B_{h}"] = summarize(hb)
        metrics[f"B_{h}"]["hits@4"] = int(sum(r["hit@4"] for r in hb))
        ext = [r for r in hb if r["source_group"] == "EXT"]
        metrics[f"EXT_{h}"] = summarize(ext)
        metrics[f"EXT_{h}"]["hits@4"] = int(sum(r["hit@4"] for r in ext))
    metrics["by_source_B"] = {g: summarize([r for r in scored if r["set"] == "B" and r["source_group"] == g])
                              for g in ("KB", "EXT")}
    cats = sorted({r["category"] for r in scored})
    metrics["by_category"] = {c: summarize([r for r in scored if r["category"] == c]) for c in cats}
    metrics["unjudged_in_top4"] = {"rows": sum(r["unjudged@4"] for r in scored),
                                   "queries": sum(1 for r in scored if r["unjudged@4"])}
    lat = [r["latency_ms"] for r in per_query]
    metrics["latency_ms"] = {"p50": pct(lat, 0.5), "p95": pct(lat, 0.95), "max": round(max(lat), 1)}
    c_rows = [r for r in per_query if r["set"] == "C"]
    metrics["set_C"] = {"n": len(c_rows),
                        "top1_score": {"min": min((r["top1_score"] for r in c_rows), default=0),
                                       "median": statistics.median([r["top1_score"] for r in c_rows]) if c_rows else 0,
                                       "max": max((r["top1_score"] for r in c_rows), default=0)}}
    ab_top1 = [r["top1_score"] for r in scored]
    metrics["set_AB_top1_score"] = {"min": min(ab_top1), "p10": pct(ab_top1, 0.10),
                                    "median": statistics.median(ab_top1)}
    if args.retriever == "legacy":
        metrics["set_C"]["oos_rate"] = round(sum(r["oos"] for r in c_rows) / max(1, len(c_rows)), 4)
        metrics["false_oos_rate_AB"] = round(sum(r["oos"] for r in scored) / max(1, len(scored)), 4)

    tag = args.tag or args.retriever
    out = RUNS / f"{date.today():%Y%m%d}_{tag}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = list(dict.fromkeys(k for r in per_query for k in r))
    with (out / "per_query.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(per_query)
    o = metrics["overall_AB"]
    lines = [f"# 检索评测：{tag}（{metrics['date']}）", "",
             f"- 评测集：`{metrics['gold_dir']}`；A+B 共 {o['n']} 题，C 组 {len(c_rows)} 题",
             f"- 时延：P50 {metrics['latency_ms']['p50']}ms，P95 {metrics['latency_ms']['p95']}ms",
             f"- 前 4 名中未判分条目：{metrics['unjudged_in_top4']['rows']} 条（涉及 {metrics['unjudged_in_top4']['queries']} 题；按无关计，数字偏保守）", "",
             "| 分组 | n | Hit@1 | Hit@4 | Hit@10 | Recall@4 | MRR@10 | nDCG@10 |", "|---|---|---|---|---|---|---|---|"]
    groups = [("A+B", o), ("A 组", metrics["set_A"]), ("B 组", metrics["set_B"]),
              ("B·KB 来源", metrics["by_source_B"]["KB"]), ("B·EXT 来源", metrics["by_source_B"]["EXT"])]
    groups += [(f"类别·{c}", v) for c, v in metrics["by_category"].items()]
    for name, v in groups:
        lines.append(f"| {name} | {v['n']} | " + " | ".join(f"{v[k]:.3f}" for k in METRIC_KEYS) + " |")
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({k: metrics[k] for k in ("overall_AB", "set_A", "set_B", "B_holdout", "EXT_holdout", "by_source_B", "latency_ms", "set_C", "unjudged_in_top4")},
                     ensure_ascii=False))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
