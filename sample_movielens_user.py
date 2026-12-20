#!/usr/bin/env python3
"""Pick one real MovieLens user with a hit and print a compact case study."""
from __future__ import annotations

import json
import os
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

from run_experiments import run

P = Path(__file__).resolve().parent
R = P / "results"
DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2")


def main():
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT u.user_id, u.username,
                   array_agg(f.movieid ORDER BY f.movieid)
                     FILTER (WHERE f.is_test AND f.sentiment = 1) AS test_items
            FROM users u JOIN feedback f ON f.user_id = u.user_id
            WHERE NOT u.is_synthetic
            GROUP BY u.user_id, u.username
            HAVING count(*) FILTER (WHERE f.is_test AND f.sentiment = 1) > 0
            ORDER BY u.user_id
        """)
        users = [dict(r) for r in cur.fetchall()]
        chosen = None
        for u in users:
            test = set(u["test_items"])
            cf = run(cur, "recommend_item_cf", user_id=u["user_id"])
            if any(r["movieid"] in test for r in cf[:10]):
                chosen = (u, test, cf)
                break
        if not chosen:
            print("no user with an Item-CF hit")
            return
        u, test, cf = chosen
        content = run(cur, "recommend", user_id=u["user_id"])
        cur.execute("""
            SELECT m.movieid, m.title, m.release_year
            FROM movies m WHERE m.movieid = ANY(%s)
        """, (list(test),))
        test_titles = {r["movieid"]: r for r in cur.fetchall()}
        cur.execute("""
            SELECT g.name, count(*) AS n
            FROM feedback f
            JOIN movie_genres mg ON mg.movieid = f.movieid
            JOIN genres g ON g.genre_id = mg.genre_id
            WHERE f.user_id = %s AND f.sentiment = 1 AND NOT f.is_test
            GROUP BY g.name ORDER BY n DESC, g.name LIMIT 6
        """, (u["user_id"],))
        profile = [dict(r) for r in cur.fetchall()]
        out = {
            "user_id": u["user_id"], "username": u["username"],
            "test_items": [dict(test_titles[x]) for x in sorted(test) if x in test_titles],
            "liked_genres": profile,
            "item_cf": [c for c in cf if True],
            "content": [c for c in content if True],
            "item_cf_hits": [r["title"] for r in cf if r["movieid"] in test],
            "content_hits": [r["title"] for r in content if r["movieid"] in test],
        }
        (R / "sample_movielens_user.json").write_text(
            json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(json.dumps({k: v for k, v in out.items()
                          if k not in ("item_cf", "content")},
                         indent=2, ensure_ascii=False, default=str))
        print("Item-CF top5:", [(r["title"], r["score"]) for r in cf[:5]])
        print("Content top5:", [(r["title"], r["score"]) for r in content[:5]])
    conn.close()


if __name__ == "__main__":
    main()
