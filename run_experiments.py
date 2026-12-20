#!/usr/bin/env python3
"""Execute the SQL queries and write reproducible experiment outputs.

Outputs (results/):
  similarity_<movieid>.csv      top-10 similar movies for sample movies
  recommend_<username>.csv      top-10 recommendations for sample users
  user_profile_<user>.json      liked genres (used to explain recommendations)
  eval_per_user.csv             held-out HitRate/Precision/Recall/NDCG
  eval_metrics.json             averaged metrics for recommender + baseline
  table_counts.csv              row counts after loading
  db_summary.json               data-quality and constraint summary
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

PROJECT_DIR = Path(__file__).resolve().parent
RESULTS = PROJECT_DIR / "results"
QUERIES = (PROJECT_DIR / "queries.sql").read_text(encoding="utf-8")
DEFAULT_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2")

SAMPLE_MOVIES = [("Spirited Away", 2001), ("Se7en", 1995),
                 ("Shadow", 2018), ("The Wandering Earth 2", 2023)]
SAMPLE_USERS = ["alice_crime_a", "bob_scifi_a", "erin_animation_a", "cold_1", "negonly_1"]


def sql_blocks(text: str):
    blocks = {}
    for name, body in re.findall(r"-- === ([a-z_]+) ===\n(.*?)(?=\n-- === |\Z)", text, re.S):
        body = "\n".join(line for line in body.splitlines()
                         if not line.strip().startswith("\\"))
        blocks[name] = body.strip().rstrip(";")
    return blocks


BLOCKS = sql_blocks(QUERIES)

DEFAULTS = {
    "neg_w": 0.4, "cf_w": 0.7, "pop_w": 0.2, "rec_w": 0.1,
    "alpha": 0.5, "seed_limit": 50, "fallback_limit": 1000, "candidate_limit": 1000,
    "w_genre": 0.45, "w_actor": 0.25, "w_director": 0.15,
    "w_year": 0.10, "w_country": 0.05,
}


def run(cur, name, **params):
    sql = BLOCKS[name]
    values = {**DEFAULTS, **params}
    for key, value in values.items():
        sql = sql.replace(f":{key}", f"{value:g}" if isinstance(value, float) else str(value))
    cur.execute(sql)
    return cur.fetchall()


def write_csv(path: Path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def ndcg(recs, test):
    dcg = sum(1.0 / math.log2(i + 2) for i, mid in enumerate(recs) if mid in test)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(min(len(test), 10)))
    return dcg / idcg if idcg else 0.0


def bootstrap_ci(values, n_boot=2000, seed=42):
    """Percentile bootstrap 95% CI for the mean of per-user metrics."""
    import random
    rng = random.Random(seed)
    n = len(values)
    if n == 0:
        return [0.0, 0.0]
    means = []
    for _ in range(n_boot):
        means.append(sum(rng.choice(values) for _ in range(n)) / n)
    means.sort()
    return [round(means[int(0.025 * n_boot)], 4), round(means[int(0.975 * n_boot)], 4)]


def main():
    RESULTS.mkdir(exist_ok=True)
    conn = psycopg2.connect(DEFAULT_DSN)
    conn.autocommit = True
    summary = {}
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        # ---- table counts -------------------------------------------------
        cur.execute("""
            SELECT 'movies' AS table_name, count(*) AS rows FROM movies
            UNION ALL SELECT 'movies_new', count(*) FROM movies WHERE source <> 'filmdb'
            UNION ALL SELECT 'movies_tmdb', count(*) FROM movies WHERE source = 'tmdb'
            UNION ALL SELECT 'movies_wikidata', count(*) FROM movies WHERE source = 'wikidata'
            UNION ALL SELECT 'people', count(*) FROM people
            UNION ALL SELECT 'credits', count(*) FROM credits
            UNION ALL SELECT 'countries', count(*) FROM countries
            UNION ALL SELECT 'genres', count(*) FROM genres
            UNION ALL SELECT 'movie_genres', count(*) FROM movie_genres
            UNION ALL SELECT 'movie_countries', count(*) FROM movie_countries
            UNION ALL SELECT 'users', count(*) FROM users
            UNION ALL SELECT 'feedback', count(*) FROM feedback
            UNION ALL SELECT 'feedback_test', count(*) FROM feedback WHERE is_test
            UNION ALL SELECT 'alt_titles', count(*) FROM alt_titles
            ORDER BY table_name
        """)
        counts = [dict(r) for r in cur.fetchall()]
        write_csv(RESULTS / "table_counts.csv", counts)

        cur.execute("""
            SELECT count(*) FILTER (WHERE overview IS NOT NULL AND overview <> '') AS with_desc,
                   count(*) FILTER (WHERE movieid IN (SELECT movieid FROM movie_genres)) AS with_genre,
                   count(*) FILTER (WHERE release_year >= 2018 AND movieid IN
                       (SELECT movieid FROM movie_countries WHERE country_code IN ('cn','hk','tw'))) AS chinese_since_2018,
                   count(*) AS total
            FROM movies WHERE source <> 'filmdb'
        """)
        quality = dict(cur.fetchone())
        quality["pct_with_desc"] = round(100 * quality["with_desc"] / quality["total"], 2)
        quality["pct_with_genre"] = round(100 * quality["with_genre"] / quality["total"], 2)
        summary["new_movie_quality"] = quality
        summary["table_counts"] = {r["table_name"]: r["rows"] for r in counts}

        # ---- similarity examples -----------------------------------------
        similarity_outputs = {}
        for title, year in SAMPLE_MOVIES:
            cur.execute("""
                SELECT movieid FROM movies
                WHERE title = %s AND release_year = %s
                ORDER BY (source = 'tmdb') DESC, movieid LIMIT 1
            """, (title, year))
            movie_id = cur.fetchone()["movieid"]
            rows = run(cur, "similar_movies", movie_id=movie_id)
            label = f"{title} ({year})"
            write_csv(RESULTS / f"similarity_{movie_id}.csv", rows)
            similarity_outputs[str(movie_id)] = {
                "label": label, "top3": [dict(r) for r in rows[:3]]}
        summary["similarity_examples"] = similarity_outputs

        # ---- sample recommendations --------------------------------------
        cur.execute("SELECT user_id, username FROM users")
        user_ids = {r["username"]: r["user_id"] for r in cur.fetchall()}
        rec_outputs = {}
        for username in SAMPLE_USERS:
            uid = user_ids[username]
            rows = run(cur, "recommend", user_id=uid)
            write_csv(RESULTS / f"recommend_{username}.csv", rows)
            cur.execute("""
                SELECT g.name, count(*) AS n
                FROM feedback f
                JOIN movie_genres mg ON mg.movieid = f.movieid
                JOIN genres g ON g.genre_id = mg.genre_id
                WHERE f.user_id = %s AND f.sentiment = 1 AND NOT f.is_test
                GROUP BY g.name ORDER BY n DESC, g.name
            """, (uid,))
            profile = [dict(r) for r in cur.fetchall()]
            (RESULTS / f"user_profile_{username}.json").write_text(
                json.dumps({"user_id": uid, "liked_genres": profile,
                            "recommendations": [dict(r) for r in rows]},
                           indent=2, ensure_ascii=False, default=str), encoding="utf-8")
            rec_outputs[username] = {"user_id": uid, "top3": [dict(r) for r in rows[:3]],
                                     "liked_genres": profile[:5]}
        summary["recommendation_examples"] = rec_outputs

        # Save sample recommendations for the compared methods too.
        for method, block in [("item_cf", "recommend_item_cf"),
                              ("hybrid", "recommend_hybrid")]:
            for username in SAMPLE_USERS:
                uid = user_ids[username]
                rows = run(cur, block, user_id=uid)
                write_csv(RESULTS / f"recommend_{method}_{username}.csv", rows)

        # ---- held-out evaluation: multi-method comparison ----------------
        METHODS = {
            "content": "recommend",
            "item_cf": "recommend_item_cf",
            "hybrid": "recommend_hybrid",
            "popular": "popular_baseline",
        }
        cur.execute("""
            SELECT u.user_id, u.username, array_agg(f.movieid ORDER BY f.movieid) AS test_items
            FROM users u
            JOIN feedback f ON f.user_id = u.user_id AND f.is_test AND f.sentiment = 1
            WHERE u.is_synthetic
            GROUP BY u.user_id, u.username
            HAVING count(*) > 0
            ORDER BY u.user_id
        """)
        eval_users = cur.fetchall()
        per_user, rec_sets = [], {m: set() for m in METHODS}
        for u in eval_users:
            test = set(u["test_items"])
            row = {"username": u["username"], "user_id": u["user_id"],
                   "test_count": len(test)}
            for method, block in METHODS.items():
                recs = [r["movieid"] for r in run(cur, block, user_id=u["user_id"])]
                hits = [m for m in recs if m in test]
                rec_sets[method].update(recs)
                row[f"{method}_hits"] = len(hits)
                row[f"{method}_hit_rate"] = 1.0 if hits else 0.0
                row[f"{method}_precision"] = len(hits) / 10.0
                row[f"{method}_recall"] = len(hits) / len(test)
                row[f"{method}_ndcg"] = round(ndcg(recs, test), 4)
                row[f"{method}_ids"] = "|".join(map(str, recs))
            row["test_ids"] = "|".join(map(str, sorted(test)))
            per_user.append(row)
        write_csv(RESULTS / "eval_methods_per_user.csv", per_user)

        # Old content-only per-user file, kept for compatibility.
        content_rows = [{
            "username": r["username"], "user_id": r["user_id"],
            "test_count": r["test_count"], "hits": r["content_hits"],
            "hit_rate": r["content_hit_rate"], "precision": r["content_precision"],
            "recall": r["content_recall"], "ndcg": r["content_ndcg"],
            "recommended_ids": r["content_ids"], "test_ids": r["test_ids"],
        } for r in per_user]
        write_csv(RESULTS / "eval_per_user.csv", content_rows)

        method_metrics = {}
        n = len(per_user)
        for method in METHODS:
            hr = [r[f"{method}_hit_rate"] for r in per_user]
            nd = [r[f"{method}_ndcg"] for r in per_user]
            method_metrics[method] = {
                "users_evaluated": n,
                "test_likes": sum(r["test_count"] for r in per_user),
                "hit_rate_at_10": round(sum(hr) / n, 4),
                "precision_at_10": round(sum(r[f"{method}_precision"] for r in per_user) / n, 4),
                "recall_at_10": round(sum(r[f"{method}_recall"] for r in per_user) / n, 4),
                "ndcg_at_10": round(sum(nd) / n, 4),
                "hit_rate_ci95": bootstrap_ci(hr),
                "ndcg_ci95": bootstrap_ci(nd),
                "catalog_coverage_at_10": round(len(rec_sets[method]) / summary["table_counts"]["movies"], 4),
                "distinct_recommended_movies": len(rec_sets[method]),
            }
        metrics = {
            "users_evaluated": n,
            "test_likes": sum(r["test_count"] for r in per_user),
            "methods": method_metrics,
        }
        # Keep the old top-level content keys for compatibility with earlier
        # report drafts.
        metrics.update({k: v for k, v in method_metrics["content"].items()
                        if k not in metrics})
        metrics["baseline_hit_rate_at_10"] = method_metrics["popular"]["hit_rate_at_10"]
        metrics["baseline_ndcg_at_10"] = method_metrics["popular"]["ndcg_at_10"]
        summary["evaluation"] = metrics
        best = max(per_user, key=lambda r: (r["content_hits"], r["content_ndcg"]))
        worst = min(per_user, key=lambda r: (r["content_hits"], r["content_ndcg"]))
        summary["evaluation_examples"] = {"best": best, "worst": worst}

        # ---- constraints / schema checks ----------------------------------
        cur.execute("""
            SELECT count(*) AS foreign_keys FROM information_schema.table_constraints
            WHERE constraint_type = 'FOREIGN KEY' AND table_schema = 'public'
        """)
        summary["foreign_keys"] = cur.fetchone()["foreign_keys"]
        cur.execute("""
            SELECT count(*) AS check_constraints FROM information_schema.table_constraints
            WHERE constraint_type = 'CHECK' AND table_schema = 'public'
        """)
        summary["check_constraints"] = cur.fetchone()["check_constraints"]
        cur.execute("""
            SELECT count(*) AS duplicate_movie_keys FROM (
                SELECT lower(title), release_year, count(*)
                FROM movies GROUP BY 1, 2 HAVING count(*) > 1
            ) d
        """)
        summary["duplicate_title_year_groups"] = cur.fetchone()["duplicate_movie_keys"]

    conn.close()
    (RESULTS / "db_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    (RESULTS / "eval_metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    print(json.dumps(quality, indent=2))


if __name__ == "__main__":
    main()
