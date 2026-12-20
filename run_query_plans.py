#!/usr/bin/env python3
"""Capture EXPLAIN (ANALYZE, BUFFERS) for the main similarity/recommendation
queries and write a small performance table."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

from run_experiments import BLOCKS, DEFAULTS

P = Path(__file__).resolve().parent
R = P / "results"
DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2")


def fill(sql, **params):
    values = {**DEFAULTS, **params}
    for key, value in values.items():
        sql = sql.replace(f":{key}", f"{value:g}" if isinstance(value, float) else str(value))
    return sql


def explain(cur, label, sql):
    t0 = time.time()
    cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql)
    rows = [r["QUERY PLAN"] for r in cur.fetchall()]
    dt = time.time() - t0
    R.joinpath("query_plans.txt").open("a", encoding="utf-8").write(
        f"\n===== {label} ({dt:.3f}s) =====\n" + "\n".join(rows) + "\n")
    return {"label": label, "wall_s": round(dt, 3),
            "plan_lines": len(rows), "plan_head": rows[:8]}


def main():
    (R / "query_plans.txt").write_text("", encoding="utf-8")
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    out = []
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT movieid FROM movies WHERE title = 'Spirited Away' LIMIT 1")
        mid = cur.fetchone()["movieid"]
        cur.execute("SELECT user_id FROM users WHERE username LIKE 'ml_%' LIMIT 1")
        uid = cur.fetchone()["user_id"]
        cur.execute("SELECT count(*) AS n FROM item_similarity")
        pairs = cur.fetchone()["n"]
        cur.execute("SELECT pg_size_pretty(pg_total_relation_size('item_similarity')) AS sz")
        size = cur.fetchone()["sz"]
        for label, block, params in [
            ("similar_movies", "similar_movies", {"movie_id": mid}),
            ("recommend_content", "recommend", {"user_id": uid}),
            ("recommend_item_cf", "recommend_item_cf", {"user_id": uid}),
            ("recommend_hybrid", "recommend_hybrid", {"user_id": uid}),
        ]:
            out.append(explain(cur, label, fill(BLOCKS[block], **params)))
    out.append({"item_similarity_pairs": pairs, "item_similarity_size": size})
    (R / "query_plans.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False))
    conn.close()


if __name__ == "__main__":
    main()
