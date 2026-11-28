"""Build the retrieval gold set v1 (ledger T-5057).

Subcommands (run in order):

  sample    Stratified sample of KB rows for group B -> b_sample.csv
            (the paraphrased query for each row is written by a reviewer /
            sub-agent into the `query` column afterwards).
  check     Leakage check: char-bigram Jaccard between each B query and the
            source row's question/title must be < 0.35.
  pool      Candidate pools for groups A and B from three retrievers
            (legacy, jieba+BM25, bge-m3 dense), top-10 each, plus the B
            source row -> pool.csv (grade column left empty for judging).
  finalize  Merge judged pool.csv into queries.csv / qrels.csv and print
            acceptance statistics.

Everything lives in artifacts/eval/retrieval_gold_v1/. The KB file is only
read, never written. Random seed is fixed so `sample` is reproducible.
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Legacy scoring sums floats while iterating a set of query tokens, so tie order
# depends on the per-process string-hash seed. Pin it so runs are reproducible.
if os.environ.get("PYTHONHASHSEED") != "0":
    import subprocess
    sys.exit(subprocess.call([sys.executable, *sys.argv], env={**os.environ, "PYTHONHASHSEED": "0"}))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

KB_FILE = ROOT / "knowledge_base_curated.csv"
EVAL_A = ROOT / "eval_set_v2_50.csv"
OUT = ROOT / "artifacts" / "eval" / "retrieval_gold_v1"
CACHE = OUT / ".cache"
SEED = 20261124
MAIN_CATEGORIES = ["化学", "通用", "生物", "设备", "废弃物", "物理", "标准", "辐射",
                   "电气", "培训", "应急", "PPE", "消防"]
B_TOTAL = 150
B_MIN_PER_CAT = 4
B_MIN_EXT = 30
JACCARD_MAX = 0.35
POOL_K = 10


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def kb_rows() -> list[dict[str, str]]:
    return read_csv(KB_FILE)


def source_group(kb_id: str) -> str:
    return "EXT" if kb_id.startswith("EXT-") else "KB"


# ---------------------------------------------------------------- sample
def cmd_sample(_: argparse.Namespace) -> None:
    rng = random.Random(SEED)
    rows = [r for r in kb_rows() if len((r.get("answer") or "").strip()) >= 30]
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        cat = r["category"] if r["category"] in MAIN_CATEGORIES else "其他"
        by_cat[cat].append(r)
    total = sum(len(v) for v in by_cat.values())
    quota = {c: max(B_MIN_PER_CAT if c in MAIN_CATEGORIES else 1,
                    round(B_TOTAL * len(v) / total)) for c, v in by_cat.items()}
    # trim the largest buckets until the total matches
    while sum(quota.values()) > B_TOTAL:
        c = max(quota, key=lambda k: quota[k])
        quota[c] -= 1
    picked: list[dict] = []
    for cat in sorted(by_cat):
        pool = sorted(by_cat[cat], key=lambda r: r["id"])
        picked.extend(rng.sample(pool, min(quota[cat], len(pool))))
    # guarantee enough EXT (English-source) rows
    ext_now = sum(source_group(r["id"]) == "EXT" for r in picked)
    if ext_now < B_MIN_EXT:
        ext_pool = sorted((r for r in rows if source_group(r["id"]) == "EXT" and r not in picked),
                          key=lambda r: r["id"])
        swap_out = [r for r in picked if source_group(r["id"]) == "KB"
                    and r["category"] in ("化学", "通用")]
        rng.shuffle(swap_out)
        for new in rng.sample(ext_pool, B_MIN_EXT - ext_now):
            old = swap_out.pop()
            picked[picked.index(old)] = new
    out = []
    for i, r in enumerate(sorted(picked, key=lambda r: (r["category"], r["id"])), 1):
        out.append({
            "qid": f"B-{i:03d}", "set": "B", "query": "", "category": r["category"],
            "source_kb_id": r["id"], "source_group": source_group(r["id"]),
            "src_title": r["title"], "src_question": r["question"],
            "src_answer": (r["answer"] or "")[:600], "src_steps": (r.get("steps") or "")[:300],
            "note": "",
        })
    write_csv(OUT / "b_sample.csv", out, list(out[0].keys()))
    print(f"sampled {len(out)} rows -> {OUT / 'b_sample.csv'}")
    print("by category:", Counter(r["category"] for r in out).most_common())
    print("by source:", Counter(r["source_group"] for r in out))


# ---------------------------------------------------------------- check
def bigrams(text: str) -> set[str]:
    t = re.sub(r"[\s\W_]+", "", (text or "").lower())
    return {t[i:i + 2] for i in range(len(t) - 1)}


def jaccard(a: str, b: str) -> float:
    x, y = bigrams(a), bigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def cmd_check(_: argparse.Namespace) -> None:
    rows = read_csv(OUT / "b_sample.csv")
    kb = {r["id"]: r for r in kb_rows()}
    bad, empty, vals = [], [], []
    for r in rows:
        q = r["query"].strip()
        if not q:
            empty.append(r["qid"])
            continue
        src = kb[r["source_kb_id"]]
        j = max(jaccard(q, src["question"]), jaccard(q, src["title"]))
        vals.append(j)
        if j >= JACCARD_MAX:
            bad.append((r["qid"], round(j, 3), q))
    print(f"queries={len(rows)} empty={len(empty)} max_jaccard={max(vals, default=0):.3f} "
          f"mean={sum(vals) / max(1, len(vals)):.3f} violations={len(bad)}")
    for b in bad:
        print("  VIOLATION", *b)
    if empty:
        print("  EMPTY", empty)
    sys.exit(1 if bad or empty else 0)


# ---------------------------------------------------------------- pool
def tokenize_zh(text: str) -> list[str]:
    import jieba
    return [t for t in jieba.lcut((text or "").lower()) if t.strip() and not re.fullmatch(r"\W+", t)]


def doc_text(r: dict[str, str]) -> str:
    return " ".join([r.get("title", ""), r.get("question", ""), r.get("answer", ""),
                     r.get("steps", ""), r.get("tags", "")])


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = [Counter(d) for d in docs]
        self.len = [len(d) for d in docs]
        self.avg = sum(self.len) / len(self.len)
        df = Counter(t for d in self.docs for t in d)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def top(self, q: list[str], k: int) -> list[int]:
        scores = []
        for i, d in enumerate(self.docs):
            s = 0.0
            for t in set(q):
                f = d.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
            if s > 0:
                scores.append((s, i))
        scores.sort(reverse=True)
        return [i for _, i in scores[:k]]


def dense_index(rows: list[dict[str, str]]):
    import numpy as np
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer("BAAI/bge-m3", device="cpu")
    model.max_seq_length = 512
    CACHE.mkdir(parents=True, exist_ok=True)
    sig = f"{len(rows)}_{os.path.getmtime(KB_FILE):.0f}"
    path = CACHE / f"bge_m3_{sig}.npy"
    if path.exists():
        emb = np.load(path)
    else:
        texts = [" ".join([r["title"], r["question"], (r["answer"] or "")[:400]]) for r in rows]
        emb = model.encode(texts, batch_size=16, normalize_embeddings=True, show_progress_bar=True)
        np.save(path, emb)
    return model, emb


def cmd_pool(_: argparse.Namespace) -> None:
    import numpy as np
    from web_demo.services.kb_service import retrieve_citations

    rows = kb_rows()
    idx = {r["id"]: i for i, r in enumerate(rows)}
    queries = [{"qid": r["id"], "set": "A", "query": r["question"], "category": r["category"],
                "source_kb_id": ""} for r in read_csv(EVAL_A)]
    queries += [{"qid": r["qid"], "set": "B", "query": r["query"], "category": r["category"],
                 "source_kb_id": r["source_kb_id"]} for r in read_csv(OUT / "b_sample.csv")
                if not r.get("note", "").startswith("junk_source")]
    print("building bm25 ...")
    bm25 = BM25([tokenize_zh(doc_text(r)) for r in rows])
    print("building dense ...")
    model, emb = dense_index(rows)
    qemb = model.encode([q["query"] for q in queries], batch_size=16, normalize_embeddings=True)
    pool_rows = []
    contrib = Counter()
    for qi, q in enumerate(queries):
        ranks: dict[str, dict[str, int]] = defaultdict(dict)
        for rank, c in enumerate(retrieve_citations(q["query"], top_k=POOL_K), 1):
            ranks[c.kb_id]["legacy"] = rank
        for rank, i in enumerate(bm25.top(tokenize_zh(q["query"]), POOL_K), 1):
            ranks[rows[i]["id"]]["bm25"] = rank
        for rank, i in enumerate(np.argsort(-(emb @ qemb[qi]))[:POOL_K], 1):
            ranks[rows[int(i)]["id"]]["dense"] = rank
        if q["source_kb_id"]:
            ranks[q["source_kb_id"]].setdefault("source", 1)
        for kb_id, rk in ranks.items():
            r = rows[idx[kb_id]]
            contrib[tuple(sorted(k for k in rk if k != "source"))] += 1
            pool_rows.append({
                "qid": q["qid"], "set": q["set"], "query": q["query"], "kb_id": kb_id,
                "legacy_rank": rk.get("legacy", ""), "bm25_rank": rk.get("bm25", ""),
                "dense_rank": rk.get("dense", ""), "is_source": "1" if "source" in rk else "",
                "title": r["title"], "question": r["question"],
                "content": " ".join([r["answer"] or "", r.get("steps") or ""])[:500],
                "grade": "",
            })
    # stable, retriever-agnostic order for judges: by qid then kb_id
    pool_rows.sort(key=lambda x: (x["qid"], x["kb_id"]))
    write_csv(OUT / "pool.csv", pool_rows, list(pool_rows[0].keys()))
    per_q = Counter(p["qid"] for p in pool_rows)
    print(f"pool rows={len(pool_rows)} queries={len(per_q)} avg/q={len(pool_rows) / len(per_q):.1f}")
    print("retriever overlap:", contrib.most_common())


# ---------------------------------------------------------------- finalize
JUDGE_DEPTH = 5  # judged pool = top-5 of each retriever + B source row (see task sheet change log)


def in_judged_pool(p: dict[str, str]) -> bool:
    return p["is_source"] == "1" or any(
        p[k] and int(p[k]) <= JUDGE_DEPTH for k in ("legacy_rank", "bm25_rank", "dense_rank"))


def load_judgements() -> dict[tuple[str, str], tuple[str, str]]:
    """judged_*.txt lines: qid|kb_id|grade|reason"""
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for f in sorted((OUT / "judgements").glob("judged_*.txt")):
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            parts = line.strip().split("|", 3)
            if len(parts) >= 3 and parts[2].strip() in ("0", "1", "2"):
                out[(parts[0].strip(), parts[1].strip())] = (parts[2].strip(), parts[3].strip() if len(parts) > 3 else "")
    return out


def cmd_finalize(_: argparse.Namespace) -> None:
    judged = load_judgements()
    pool = [p for p in read_csv(OUT / "pool.csv") if in_judged_pool(p)]
    # judges occasionally drop the hash suffix of long EXT ids; repair only when
    # the prefix maps to exactly one candidate of the same query
    by_q = defaultdict(set)
    for p in pool:
        by_q[p["qid"]].add(p["kb_id"])
    for (qid, kb), v in list(judged.items()):
        if kb in by_q[qid]:
            continue
        cands = [k for k in by_q[qid] if k.startswith(kb + "-")]
        if len(cands) == 1 and (qid, cands[0]) not in judged:
            judged[(qid, cands[0])] = v
            print(f"repaired id {qid} {kb} -> {cands[0]}")
    # round-2 strict re-judgement (after the owner-delegated spot check failed on
    # leniency) overrides round-1 grades; same prefix repair for truncated ids
    for f in sorted((OUT / "judgements").glob("rejudge_r*.txt")):
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            parts = line.strip().split("|", 3)
            if line.startswith("#") or len(parts) < 3 or parts[2].strip() not in ("0", "1", "2"):
                continue
            qid, kb = parts[0].strip(), parts[1].strip()
            if kb not in by_q[qid]:
                cands = [k for k in by_q[qid] if k.startswith(kb + "-")]
                if len(cands) != 1:
                    raise SystemExit(f"rejudge id not in pool: {qid} {kb} ({f.name})")
                kb = cands[0]
            judged[(qid, kb)] = (parts[2].strip(), parts[3].strip() if len(parts) > 3 else "")
    missing = [(p["qid"], p["kb_id"]) for p in pool if (p["qid"], p["kb_id"]) not in judged]
    if missing:
        print(f"ERROR: {len(missing)} judged-pool rows have no grade, e.g. {missing[:5]}")
        sys.exit(1)
    for p in pool:
        p["grade"], p["reason"] = judged[(p["qid"], p["kb_id"])]
    write_csv(OUT / "judged_pool.csv", pool, list(pool[0].keys()))
    b = {r["qid"]: r for r in read_csv(OUT / "b_sample.csv")}
    a = read_csv(EVAL_A)
    c = read_csv(OUT / "c_oos.csv")
    queries = [{"qid": r["id"], "set": "A", "query": r["question"], "category": r["category"],
                "source_kb_id": "", "source_group": "", "note": ""} for r in a]
    dropped = []
    src_grade = {(p["qid"], p["kb_id"]): p["grade"] for p in pool}
    junk = []
    for qid, r in b.items():
        if r.get("note", "").startswith("junk_source"):
            junk.append(qid)
            continue
        if src_grade.get((qid, r["source_kb_id"])) != "2":
            dropped.append(qid)
            continue
        queries.append({k: r[k] for k in ("qid", "set", "query", "category", "source_kb_id",
                                          "source_group", "note")})
    queries += [{"qid": r["qid"], "set": "C", "query": r["query"], "category": "超范围",
                 "source_kb_id": "", "source_group": "", "note": r.get("note", "")} for r in c]
    has2 = {p["qid"] for p in pool if p["grade"] == "2"}
    for q in queries:  # A questions the KB cannot answer directly: kept, flagged, not scored
        if q["set"] == "A" and q["qid"] not in has2:
            q["note"] = "no_grade2:KB 中没有直接回答该问点的条目，不计入命中率"
    keep = {q["qid"] for q in queries}
    qrels = [{"qid": p["qid"], "kb_id": p["kb_id"], "grade": p["grade"]}
             for p in pool if p["qid"] in keep and p["grade"] != "0"]
    write_csv(OUT / "queries.csv", queries, ["qid", "set", "query", "category", "source_kb_id",
                                             "source_group", "note"])
    write_csv(OUT / "qrels.csv", qrels, ["qid", "kb_id", "grade"])
    rel2 = defaultdict(list)
    for p in pool:
        if p["grade"] == "2" and p["qid"] in keep:
            rel2[p["qid"]].append(p)
    no_rel = [q["qid"] for q in queries if q["set"] in "AB" and not rel2[q["qid"]]]
    legacy_only = sum(1 for ps in rel2.values() for p in ps
                      if p["legacy_rank"] and not p["bm25_rank"] and not p["dense_rank"])
    total_rel = sum(len(v) for v in rel2.values())
    sets = Counter(q["set"] for q in queries)
    print(f"queries: {dict(sets)}  dropped B (source not grade 2): {dropped}  junk sources: {junk}")
    print(f"A/B queries without any grade-2: {len(no_rel)} {no_rel}")
    print(f"grade-2 rels={total_rel} avg/q={total_rel / max(1, len(rel2)):.2f} "
          f"legacy-only share={legacy_only / max(1, total_rel):.1%}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sample", "check", "pool", "finalize"):
        sub.add_parser(name)
    args = ap.parse_args()
    {"sample": cmd_sample, "check": cmd_check, "pool": cmd_pool, "finalize": cmd_finalize}[args.cmd](args)


if __name__ == "__main__":
    main()
