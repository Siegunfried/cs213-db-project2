#!/usr/bin/env python3
"""Import real MovieLens feedback into the CS213 Project 2 database.

The script maps MovieLens movies to FilmDB movies in two steps:

1. exact TMDb id (``links.csv`` -> ``movies.external_id`` for TMDb rows);
2. normalised title + release year, preferring a TMDb row and then the
   lowest movie id.

Ratings are converted to binary feedback: rating >= 4 is a like (+1),
rating <= 2 is a dislike (-1), rating 3 is neutral and skipped.  For every
user the latest three positive ratings are marked ``is_test = true`` so the
same leave-latest-three-out protocol can be used for real and synthetic users.
Synthetic users from ``generate_data.py`` are kept for cold-start and
negative-only demonstrations.

Usage:
    python movielens_import.py
    python movielens_import.py --min-ratings 10 --min-positives 5 --holdout 3
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
DEFAULT_ML_DIR = DATA_DIR / "raw" / "movielens" / "ml-latest-small"
MAPPING_CSV = DATA_DIR / "movielens_mapping.csv"
REPORT_JSON = DATA_DIR / "movielens_import_report.json"
DEFAULT_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2"
)

SOURCE_PRIORITY = {"tmdb": 0, "filmdb": 1, "wikidata": 2}


def norm_title(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z㐀-鿿]+", "", text)


def parse_ml_title(raw: str):
    """Return (title, year) for a MovieLens title such as 'Toy Story (1995)'."""
    raw = (raw or "").strip()
    m = re.match(r"^(.*?)\s*\((\d{4})\)\s*$", raw)
    if m:
        return m.group(1).strip(), int(m.group(2))
    return raw, None


def load_db_movies(cur):
    cur.execute("""
        SELECT movieid, title, release_year, source, external_id, vote_count
        FROM movies
    """)
    rows = [dict(r) for r in cur.fetchall()]
    by_tmdb = {}
    by_title = defaultdict(list)
    for r in rows:
        if r["source"] == "tmdb" and r["external_id"]:
            by_tmdb[str(r["external_id"])] = r
        by_title[(norm_title(r["title"]), r["release_year"])].append(r)
    for candidates in by_title.values():
        candidates.sort(key=lambda r: (
            SOURCE_PRIORITY.get(r["source"], 9),
            -(r["vote_count"] or 0),
            r["movieid"],
        ))
    return rows, by_tmdb, by_title


def load_ml(ml_dir: Path):
    movies = {}
    with (ml_dir / "movies.csv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            title, year = parse_ml_title(row["title"])
            movies[row["movieId"]] = {
                "title": title,
                "year": year,
                "genres": row.get("genres", ""),
            }
    links = {}
    with (ml_dir / "links.csv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            links[row["movieId"]] = {
                "imdbId": (row.get("imdbId") or "").strip(),
                "tmdbId": (row.get("tmdbId") or "").strip(),
            }
    return movies, links


def build_mapping(movies, links, by_tmdb, by_title):
    mapping = {}
    used = set()
    rows = []
    for ml_id, info in movies.items():
        title, year = info["title"], info["year"]
        tmdb_id = links.get(ml_id, {}).get("tmdbId", "")
        target = None
        method = None
        if tmdb_id.isdigit() and tmdb_id in by_tmdb:
            cand = by_tmdb[tmdb_id]
            if cand["movieid"] not in used:
                target = cand
                method = "tmdb_id"
        if target is None and year is not None:
            for cand in by_title.get((norm_title(title), year), []):
                if cand["movieid"] not in used:
                    target = cand
                    method = "title_year"
                    break
        if target is None:
            rows.append({
                "ml_movieId": ml_id, "db_movieid": "",
                "match_method": "unmatched", "ml_title": title,
                "ml_year": year if year is not None else "",
                "db_title": "", "db_year": "", "db_source": "",
                "genres": info["genres"],
            })
            continue
        used.add(target["movieid"])
        mapping[ml_id] = target["movieid"]
        rows.append({
            "ml_movieId": ml_id, "db_movieid": target["movieid"],
            "match_method": method, "ml_title": title,
            "ml_year": year if year is not None else "",
            "db_title": target["title"], "db_year": target["release_year"],
            "db_source": target["source"], "genres": info["genres"],
        })
    return mapping, rows


def insert_users(cur, users):
    """Insert MovieLens users and return ml_id -> database user_id."""
    id_map = {}
    for ml_id, created_at in users:
        username = f"ml_{ml_id}"
        cur.execute("""
            INSERT INTO users(username, display_name, country_code,
                              created_at, is_synthetic)
            VALUES (%s, %s, NULL, %s, false)
            ON CONFLICT (username) DO UPDATE
              SET display_name = EXCLUDED.display_name,
                  created_at = EXCLUDED.created_at,
                  is_synthetic = false
            RETURNING user_id
        """, (username, f"MovieLens user {ml_id}", created_at))
        id_map[ml_id] = cur.fetchone()["user_id"]
    return id_map


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ml-dir", default=str(DEFAULT_ML_DIR))
    ap.add_argument("--min-ratings", type=int, default=10)
    ap.add_argument("--min-positives", type=int, default=5)
    ap.add_argument("--holdout", type=int, default=3)
    args = ap.parse_args()
    ml_dir = Path(args.ml_dir)
    if not (ml_dir / "ratings.csv").exists():
        raise SystemExit(f"MovieLens data not found under {ml_dir}")

    conn = psycopg2.connect(DEFAULT_DSN)
    conn.autocommit = False
    stats = {}
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        db_rows, by_tmdb, by_title = load_db_movies(cur)
        movies, links = load_ml(ml_dir)
        mapping, map_rows = build_mapping(movies, links, by_tmdb, by_title)
        MAPPING_CSV.parent.mkdir(parents=True, exist_ok=True)
        with MAPPING_CSV.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(map_rows[0].keys()))
            writer.writeheader()
            writer.writerows(map_rows)

        # Read ratings and group by user.  Keep the timestamp for the
        # temporal holdout and for auditability.
        by_user = defaultdict(list)
        total_ratings = 0
        matched_ratings = 0
        with (ml_dir / "ratings.csv").open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                total_ratings += 1
                ml_movie = row["movieId"]
                if ml_movie not in mapping:
                    continue
                matched_ratings += 1
                rating = float(row["rating"])
                if rating >= 4:
                    sentiment = 1
                elif rating <= 2:
                    sentiment = -1
                else:
                    continue
                by_user[row["userId"]].append({
                    "movieid": mapping[ml_movie],
                    "sentiment": sentiment,
                    "rated_at": datetime.fromtimestamp(
                        int(row["timestamp"]), tz=timezone.utc),
                })

        eligible = {}
        for ml_id, items in by_user.items():
            if len(items) < args.min_ratings:
                continue
            positives = [x for x in items if x["sentiment"] == 1]
            if len(positives) < args.min_positives:
                continue
            eligible[ml_id] = items

        # Clear a previous MovieLens import, but keep synthetic users/feedback.
        cur.execute("DELETE FROM feedback WHERE source = 'movielens'")
        cur.execute("DELETE FROM users WHERE username LIKE 'ml_%'")

        users = []
        for ml_id, items in eligible.items():
            created = min(x["rated_at"] for x in items)
            users.append((ml_id, created))
        id_map = insert_users(cur, users)

        feedback_rows = []
        test_total = 0
        for ml_id, items in eligible.items():
            uid = id_map[ml_id]
            positives = sorted(
                [x for x in items if x["sentiment"] == 1],
                key=lambda x: x["rated_at"], reverse=True)
            holdout_ids = {x["movieid"] for x in positives[:args.holdout]}
            for x in items:
                is_test = x["movieid"] in holdout_ids and x["sentiment"] == 1
                test_total += int(is_test)
                feedback_rows.append((
                    uid, x["movieid"], x["sentiment"], x["rated_at"],
                    "movielens", is_test,
                ))

        execute_values(cur, """
            INSERT INTO feedback(user_id, movieid, sentiment, rated_at,
                                 source, is_test)
            VALUES %s
            ON CONFLICT (user_id, movieid) DO UPDATE
              SET sentiment = EXCLUDED.sentiment,
                  rated_at = EXCLUDED.rated_at,
                  source = EXCLUDED.source,
                  is_test = EXCLUDED.is_test
        """, feedback_rows, page_size=10000)

        cur.execute("REFRESH MATERIALIZED VIEW movie_features")
        cur.execute("REFRESH MATERIALIZED VIEW item_similarity")
        cur.execute("ANALYZE feedback")
        cur.execute("ANALYZE users")
        conn.commit()

        stats = {
            "ml_movies": len(movies),
            "mapped_movies": len(mapping),
            "unmatched_movies": len(movies) - len(mapping),
            "ratings_total": total_ratings,
            "ratings_matched": matched_ratings,
            "ratings_matched_pct": round(100 * matched_ratings / total_ratings, 2),
            "eligible_users": len(eligible),
            "feedback_rows": len(feedback_rows),
            "test_likes": test_total,
            "min_ratings": args.min_ratings,
            "min_positives": args.min_positives,
            "holdout": args.holdout,
            "db_movies": len(db_rows),
        }
        REPORT_JSON.write_text(
            json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")

    conn.close()
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    print(f"mapping: {MAPPING_CSV}")
    print(f"report : {REPORT_JSON}")


if __name__ == "__main__":
    main()
