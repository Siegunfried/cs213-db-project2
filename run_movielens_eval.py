#!/usr/bin/env python3
"""Evaluate the SQL recommenders on the real MovieLens users and run
parameter sweeps / ablations.

The core recommendation logic stays in ``queries.sql``; this script only
executes the SQL blocks, aggregates per-user metrics, and writes reproducible
CSV/JSON outputs under ``results/``.

Usage:
    python run_movielens_eval.py --eval
    python run_movielens_eval.py --tune --sample 100
    python run_movielens_eval.py --ablation --sample 100
    python run_movielens_eval.py --all --sample 100
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import psycopg2
from psycopg2.extras import RealDictCursor
from scipy import stats

from run_experiments import BLOCKS, DEFAULTS, RESULTS, run

DEFAULT_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2"
)
METHODS = {
    "content": "recommend",
    "item_cf": "recommend_item_cf",
    "hybrid": "recommend_hybrid",
    "popular": "popular_baseline",
}


def bootstrap_ci(values, n_boot=10000, seed=42):
    rng = random.Random(seed)
    vals = list(values)
    if not vals:
        return [0.0, 0.0]
    means = []
    for _ in range(n_boot):
        means.append(sum(rng.choice(vals) for _ in vals) / len(vals))
    means.sort()
    return [round(means[int(0.025 * n_boot)], 4),
            round(means[int(0.975 * n_boot)], 4)]


def bootstrap_diff_ci(a, b, n_boot=10000, seed=42):
    """Paired bootstrap CI for mean(a - b)."""
    rng = random.Random(seed)
    pairs = list(zip(a, b))
    diffs = []
    for _ in range(n_boot):
        sample = [rng.choice(pairs) for _ in pairs]
        diffs.append(sum(x - y for x, y in sample) / len(sample))
    diffs.sort()
    return [round(diffs[int(0.025 * n_boot)], 4),
            round(diffs[int(0.975 * n_boot)], 4)]


def ndcg(recs, test):
    dcg = sum(1.0 / math.log2(i + 2) for i, mid in enumerate(recs) if mid in test)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(test), 10)))
    return dcg / idcg if idcg else 0.0


def mrr(recs, test):
    for i, mid in enumerate(recs):
        if mid in test:
            return 1.0 / (i + 1)
    return 0.0


def diversity(recs, genre_sets):
    sets = [genre_sets.get(m, set()) for m in recs]
    pairs = []
    for i in range(len(sets)):
        for j in range(i + 1, len(sets)):
            a, b = sets[i], sets[j]
            union = a | b
            pairs.append(0.0 if not union else 1.0 - len(a & b) / len(union))
    return sum(pairs) / len(pairs) if pairs else 0.0


def novelty(recs, vote_counts, max_log):
    vals = []
    for m in recs:
        vc = vote_counts.get(m)
        if vc is None:
            vals.append(1.0)
        else:
            vals.append(max(0.0, 1.0 - math.log1p(vc) / max_log))
    return sum(vals) / len(vals) if vals else 0.0


def load_context(cur):
    cur.execute("SELECT count(*) AS n FROM movies")
    catalog = cur.fetchone()["n"]
    cur.execute("SELECT max(vote_count) AS m FROM movies")
    maxv = cur.fetchone()["m"] or 1
    max_log = math.log1p(maxv)
    cur.execute("""
        SELECT movieid, array_agg(genre_id) AS genres
        FROM movie_genres GROUP BY movieid
    """)
    genre_sets = {r["movieid"]: set(r["genres"]) for r in cur.fetchall()}
    cur.execute("SELECT movieid, vote_count FROM movies")
    vote_counts = {r["movieid"]: r["vote_count"] for r in cur.fetchall()}
    return catalog, max_log, genre_sets, vote_counts


def load_users(cur, dataset="movielens"):
    where = ""
    if dataset == "movielens":
        where = "AND NOT u.is_synthetic"
    elif dataset == "synthetic":
        where = "AND u.is_synthetic"
    cur.execute(f"""
        SELECT u.user_id, u.username, u.is_synthetic,
               array_agg(f.movieid ORDER BY f.movieid)
                 FILTER (WHERE f.is_test AND f.sentiment = 1) AS test_items
        FROM users u
        JOIN feedback f ON f.user_id = u.user_id
        WHERE 1=1 {where}
        GROUP BY u.user_id, u.username, u.is_synthetic
        HAVING count(*) FILTER (WHERE f.is_test AND f.sentiment = 1) > 0
        ORDER BY u.user_id
    """)
    return [dict(r) for r in cur.fetchall()]


def evaluate_user(cur, user, context):
    catalog, max_log, genre_sets, vote_counts = context
    test = set(user["test_items"])
    row = {"user_id": user["user_id"], "username": user["username"],
           "is_synthetic": user["is_synthetic"], "test_count": len(test)}
    rec_sets = {}
    for method, block in METHODS.items():
        recs = [r["movieid"] for r in run(cur, block, user_id=user["user_id"])]
        rec_sets[method] = recs
        hits = [m for m in recs if m in test]
        row[f"{method}_hits"] = len(hits)
        row[f"{method}_hit_rate"] = 1.0 if hits else 0.0
        row[f"{method}_precision"] = len(hits) / 10.0
        row[f"{method}_recall"] = len(hits) / len(test) if test else 0.0
        row[f"{method}_ndcg"] = round(ndcg(recs, test), 4)
        row[f"{method}_mrr"] = round(mrr(recs, test), 4)
        row[f"{method}_diversity"] = round(diversity(recs, genre_sets), 4)
        row[f"{method}_novelty"] = round(novelty(recs, vote_counts, max_log), 4)
        row[f"{method}_ids"] = "|".join(map(str, recs))
    row["test_ids"] = "|".join(map(str, sorted(test)))
    row["_rec_sets"] = rec_sets
    return row


def aggregate(rows):
    methods = {}
    n = len(rows)
    for method in METHODS:
        hr = [r[f"{method}_hit_rate"] for r in rows]
        nd = [r[f"{method}_ndcg"] for r in rows]
        recs = set()
        for r in rows:
            recs.update(r["_rec_sets"][method])
        methods[method] = {
            "users": n,
            "hit_rate_at_10": round(sum(hr) / n, 4),
            "precision_at_10": round(sum(r[f"{method}_precision"] for r in rows) / n, 4),
            "recall_at_10": round(sum(r[f"{method}_recall"] for r in rows) / n, 4),
            "ndcg_at_10": round(sum(nd) / n, 4),
            "mrr_at_10": round(sum(r[f"{method}_mrr"] for r in rows) / n, 4),
            "diversity": round(sum(r[f"{method}_diversity"] for r in rows) / n, 4),
            "novelty": round(sum(r[f"{method}_novelty"] for r in rows) / n, 4),
            "hit_rate_ci95": bootstrap_ci(hr),
            "ndcg_ci95": bootstrap_ci(nd),
            "distinct_movies": len(recs),
        }
    # Paired tests and bootstrap differences for the main comparisons.
    comparisons = [("item_cf", "content"), ("item_cf", "hybrid"),
                   ("hybrid", "content")]
    sig = {}
    for a, b in comparisons:
        key = f"{a}_vs_{b}"
        ah = [r[f"{a}_hit_rate"] for r in rows]
        bh = [r[f"{b}_hit_rate"] for r in rows]
        an = [r[f"{a}_ndcg"] for r in rows]
        bn = [r[f"{b}_ndcg"] for r in rows]
        try:
            wh = stats.wilcoxon(ah, bh)
            wn = stats.wilcoxon(an, bn)
            p_h, p_n = float(wh.pvalue), float(wn.pvalue)
        except Exception:
            p_h = p_n = float("nan")
        sig[key] = {
            "hr_mean_diff": round(sum(ah) / n - sum(bh) / n, 4),
            "hr_diff_ci95": bootstrap_diff_ci(ah, bh),
            "hr_wilcoxon_p": round(p_h, 6),
            "ndcg_mean_diff": round(sum(an) / n - sum(bn) / n, 4),
            "ndcg_diff_ci95": bootstrap_diff_ci(an, bn),
            "ndcg_wilcoxon_p": round(p_n, 6),
        }
    return {"users": n, "methods": methods, "significance": sig}


def _eval_chunk(args):
    users_chunk, context = args
    conn = psycopg2.connect(DEFAULT_DSN)
    conn.autocommit = True
    rows = []
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        for user in users_chunk:
            rows.append(evaluate_user(cur, user, context))
    conn.close()
    return rows


def run_eval(cur, users, out_prefix="movielens", workers=1):
    context = load_context(cur)
    if workers > 1:
        # Split users round-robin; each worker has its own connection.
        chunks = [users[i::workers] for i in range(workers)]
        chunks = [c for c in chunks if c]
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            results = list(pool.map(_eval_chunk, [(c, context) for c in chunks]))
        rows = [row for chunk_rows in results for row in chunk_rows]
        print(f"  evaluated {len(rows)}/{len(users)} users with {len(chunks)} workers",
              flush=True)
    else:
        rows = []
        for i, user in enumerate(users, 1):
            rows.append(evaluate_user(cur, user, context))
            if i % 25 == 0:
                print(f"  evaluated {i}/{len(users)} users", flush=True)
    plain = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    with (RESULTS / f"{out_prefix}_per_user.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(plain[0].keys()))
        writer.writeheader()
        writer.writerows(plain)
    agg = aggregate(rows)
    (RESULTS / f"{out_prefix}_eval.json").write_text(
        json.dumps(agg, indent=2, ensure_ascii=False), encoding="utf-8")
    return agg


def _config_chunk(args):
    users_chunk, config, block = args
    conn = psycopg2.connect(DEFAULT_DSN)
    conn.autocommit = True
    vals = []
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        for user in users_chunk:
            recs = [r["movieid"] for r in run(cur, block, user_id=user["user_id"], **config)]
            test = set(user["test_items"])
            hits = [m for m in recs if m in test]
            vals.append((1.0 if hits else 0.0, ndcg(recs, test), mrr(recs, test)))
    conn.close()
    return vals


def config_eval(cur, users, config, block="recommend", workers=1):
    """Evaluate one parameter configuration on a user sample."""
    if workers > 1:
        chunks = [users[i::workers] for i in range(workers)]
        chunks = [c for c in chunks if c]
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            parts = list(pool.map(_config_chunk,
                                  [(c, config, block) for c in chunks]))
        vals = [v for part in parts for v in part]
        hr = [v[0] for v in vals]
        nd = [v[1] for v in vals]
        mrr_vals = [v[2] for v in vals]
    else:
        hr, nd, mrr_vals = [], [], []
        for user in users:
            recs = [r["movieid"] for r in run(cur, block, user_id=user["user_id"], **config)]
            test = set(user["test_items"])
            hits = [m for m in recs if m in test]
            hr.append(1.0 if hits else 0.0)
            nd.append(ndcg(recs, test))
            mrr_vals.append(mrr(recs, test))
    n = len(users)
    return {
        "users": n,
        "hit_rate_at_10": round(sum(hr) / n, 4),
        "ndcg_at_10": round(sum(nd) / n, 4),
        "mrr_at_10": round(sum(mrr_vals) / n, 4),
    }


def run_tuning(cur, users, workers=1):
    rows = []
    # Hybrid mixing weight: 0 = pure Item-CF, 1 = pure content.
    for alpha in [0.0, 0.25, 0.5, 0.75, 1.0]:
        m = config_eval(cur, users, {"alpha": alpha, "seed_limit": 20},
                        block="recommend_hybrid", workers=workers)
        rows.append({"sweep": "hybrid_alpha", "value": alpha, **m})
        print("  alpha", alpha, m, flush=True)
    # Negative-feedback penalty on Item-CF (fast, materialised item_sim).
    for neg_w in [0.0, 0.4, 0.8, 1.2]:
        m = config_eval(cur, users, {"neg_w": neg_w, "seed_limit": 20},
                        block="recommend_item_cf", workers=workers)
        rows.append({"sweep": "item_cf_neg_w", "value": neg_w, **m})
        print("  neg_w", neg_w, m, flush=True)
    # Popularity / recency trade-off on the content recommender.
    for pop_w in [0.0, 0.1, 0.2, 0.3]:
        rec_w = 0.1
        cf_w = 1.0 - pop_w - rec_w
        m = config_eval(cur, users,
                        {"pop_w": pop_w, "rec_w": rec_w, "cf_w": cf_w,
                         "seed_limit": 20}, block="recommend", workers=workers)
        rows.append({"sweep": "content_pop_w", "value": pop_w, **m})
        print("  pop_w", pop_w, m, flush=True)
    with (RESULTS / "tuning.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return rows


def run_ablation(cur, users, workers=1):
    configs = [
        ("full", {}),
        ("no_negative", {"neg_w": 0.0}),
        ("no_popularity", {"pop_w": 0.0, "cf_w": 0.8, "rec_w": 0.2}),
        ("no_recency", {"rec_w": 0.0, "cf_w": 0.8, "pop_w": 0.2}),
        ("no_actor", {"w_actor": 0.0}),
        ("no_director", {"w_director": 0.0}),
        ("no_country", {"w_country": 0.0}),
        ("no_year", {"w_year": 0.0}),
    ]
    rows = []
    for name, cfg in configs:
        cfg = {**cfg, "seed_limit": 20}
        m = config_eval(cur, users, cfg, block="recommend", workers=workers)
        rows.append({"variant": name, **m})
        print("  ablation", name, m, flush=True)
    with (RESULTS / "ablation.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--tune", action="store_true")
    ap.add_argument("--ablation", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dataset", default="movielens",
                    choices=["movielens", "synthetic", "all"])
    ap.add_argument("--sample", type=int, default=0,
                    help="random user sample for tuning/ablation")
    ap.add_argument("--max-users", type=int, default=0,
                    help="cap the full evaluation for a smoke test")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args()
    if not (args.eval or args.tune or args.ablation or args.all):
        args.eval = True

    conn = psycopg2.connect(DEFAULT_DSN)
    conn.autocommit = True
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        users = load_users(cur, args.dataset)
        if args.max_users and args.max_users < len(users):
            users = users[:args.max_users]
        print(f"loaded {len(users)} {args.dataset} users with held-out likes", flush=True)
        if args.eval or args.all:
            print("== full evaluation ==", flush=True)
            agg = run_eval(cur, users, out_prefix=args.dataset, workers=args.workers)
            print(json.dumps(agg, indent=2, ensure_ascii=False)[:2000], flush=True)
        sample = users
        if args.sample and args.sample < len(users):
            rng = random.Random(args.seed)
            sample = rng.sample(users, args.sample)
            print(f"using {len(sample)} users for tuning/ablation", flush=True)
        if args.tune or args.all:
            print("== tuning ==", flush=True)
            run_tuning(cur, sample, workers=args.workers)
        if args.ablation or args.all:
            print("== ablation ==", flush=True)
            run_ablation(cur, sample, workers=args.workers)
    conn.close()


if __name__ == "__main__":
    main()
