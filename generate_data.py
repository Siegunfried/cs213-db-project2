#!/usr/bin/env python3
"""Load the new movies into PostgreSQL and generate users / feedback.

Prerequisites
-------------
1. schema.sql applied.
2. load_filmdb.py executed (creates data/filmdb_movies.csv).
3. data/new_movies.csv exists, or run this script with --build.

What it does
------------
* Ensures every country / genre / person referenced by the new movies exists.
* Upserts 2,700+ movies from TMDb 5000 + Wikidata (2018-2025 Chinese films).
* Adds genres, countries, directors and actors (many-to-many linking tables).
* Generates 30 synthetic users with positive and negative feedback; three
  users are cold-start and three have only negative feedback.
* Refreshes the movie_features materialised view.

Re-running is safe: movies are keyed by (source, external_id), genres and
credits use ON CONFLICT DO NOTHING/UPDATE.

Usage:
    python generate_data.py [--build] [--refresh]
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

from build_dataset import CONTINENT_BY_CODE, build

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
NEW_MOVIES = DATA_DIR / "new_movies.csv"
DEFAULT_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2")

PROFILES = [
    ("alice_crime", "Alice Chen", "hk", ["Crime", "Thriller", "Mystery"], ["Horror"]),
    ("bob_scifi", "Bob Li", "us", ["Science Fiction", "Action", "Adventure"], ["Romance"]),
    ("carol_drama", "Carol Wang", "cn", ["Drama", "Romance"], ["Horror"]),
    ("dave_comedy", "Dave Zhang", "cn", ["Comedy"], ["Documentary"]),
    ("erin_animation", "Erin Liu", "tw", ["Animation", "Family", "Adventure"], ["Horror"]),
    ("frank_history", "Frank Wu", "cn", ["History", "War", "Drama"], ["Comedy"]),
    ("grace_horror", "Grace Zhou", "us", ["Horror", "Thriller"], ["Romance"]),
    ("heidi_romance", "Heidi Sun", "cn", ["Romance", "Drama"], ["War"]),
    ("ivan_action", "Ivan Xu", "hk", ["Action", "Crime"], ["Animation"]),
    ("judy_doc", "Judy Gao", "cn", ["Documentary", "History"], ["Horror"]),
    ("kevin_fantasy", "Kevin Ma", "us", ["Fantasy", "Adventure", "Family"], ["War"]),
    ("linda_music", "Linda He", "cn", ["Music", "Drama"], ["Horror"]),
]


def split_name(name: str):
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name:
        return None, ""
    parts = name.rsplit(" ", 1)
    if len(parts) == 1:
        return None, parts[0][:100]
    return parts[0][:100], parts[1][:100]


def clean_key(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "").strip().lower())


def load_new_movies(build_first: bool, refresh: bool):
    if build_first or not NEW_MOVIES.exists():
        build(refresh)
    with NEW_MOVIES.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        for col in ("countries", "genres", "directors", "actors", "alt_titles"):
            row[col] = json.loads(row[col] or "[]")
    return rows


def ensure_countries(cur, rows):
    wanted = {}
    for row in rows:
        for c in row["countries"]:
            wanted[c["code"]] = c["name"]
    cur.execute("SELECT country_code, country_name FROM countries")
    by_code = {code.strip(): name for code, name in cur.fetchall()}
    by_name = {name.lower(): code for code, name in by_code.items()}
    code_map = {}
    new = []
    for code, name in wanted.items():
        if code in by_code:
            code_map[code] = code
        elif name.lower() in by_name:
            # The old FilmDB sometimes uses a different ISO code (e.g. Spain
            # is 'sp' in FilmDB but 'es' in TMDb).  Reuse the existing code.
            code_map[code] = by_name[name.lower()]
        else:
            code_map[code] = code
            by_name[name.lower()] = code
            new.append((code, name, CONTINENT_BY_CODE.get(code, "OTHER")))
    if new:
        execute_values(cur, """
            INSERT INTO countries(country_code, country_name, continent)
            VALUES %s ON CONFLICT (country_code) DO NOTHING
        """, new)
    return len(new), code_map


def ensure_genres(cur, rows):
    names = sorted({g for row in rows for g in row["genres"] if g})
    if names:
        execute_values(cur, """
            INSERT INTO genres(name) VALUES %s ON CONFLICT (name) DO NOTHING
        """, [(g,) for g in names])
    cur.execute("SELECT name, genre_id FROM genres")
    return {name: gid for name, gid in cur.fetchall()}


def upsert_movies(cur, rows):
    data = []
    for r in rows:
        data.append((
            r["title"][:300], (r["original_title"] or None), int(r["release_year"]),
            int(r["runtime"]) if r["runtime"] else None, r["overview"],
            float(r["rating"]) if r["rating"] else None,
            int(r["vote_count"]) if r["vote_count"] else None,
            float(r["popularity"]) if r["popularity"] else None,
            r["source"], r["external_id"],
        ))
    execute_values(cur, """
        INSERT INTO movies(title, original_title, release_year, runtime, overview,
                           rating, vote_count, popularity, source, external_id)
        VALUES %s
        ON CONFLICT (source, external_id) DO UPDATE SET
            title = EXCLUDED.title,
            original_title = EXCLUDED.original_title,
            release_year = EXCLUDED.release_year,
            runtime = EXCLUDED.runtime,
            overview = EXCLUDED.overview,
            rating = EXCLUDED.rating,
            vote_count = EXCLUDED.vote_count,
            popularity = EXCLUDED.popularity
    """, data, page_size=400)
    cur.execute("SELECT source, external_id, movieid FROM movies WHERE source <> 'filmdb'")
    return {(s, e): mid for s, e, mid in cur.fetchall()}


def upsert_movie_countries(cur, rows, movie_ids, code_map):
    data = []
    for r in rows:
        mid = movie_ids[(r["source"], r["external_id"])]
        for i, c in enumerate(r["countries"]):
            data.append((mid, code_map.get(c["code"], c["code"]), i == 0))
    execute_values(cur, """
        INSERT INTO movie_countries(movieid, country_code, is_primary)
        VALUES %s
        ON CONFLICT (movieid, country_code) DO UPDATE
          SET is_primary = movie_countries.is_primary OR EXCLUDED.is_primary
    """, data, page_size=1000)


def upsert_movie_genres(cur, rows, movie_ids, genre_ids):
    data = []
    for r in rows:
        mid = movie_ids[(r["source"], r["external_id"])]
        for g in r["genres"]:
            if g in genre_ids:
                data.append((mid, genre_ids[g]))
    execute_values(cur, """
        INSERT INTO movie_genres(movieid, genre_id) VALUES %s
        ON CONFLICT (movieid, genre_id) DO NOTHING
    """, data, page_size=2000)


def upsert_people(cur, rows):
    with_tmdb = {}
    without_tmdb = {}
    for row in rows:
        for role in ("directors", "actors"):
            for p in row[role]:
                name = (p.get("name") or "").strip()
                if not name:
                    continue
                if p.get("id"):
                    with_tmdb[int(p["id"])] = name
                else:
                    without_tmdb[clean_key(name)] = name

    if with_tmdb:
        data = []
        for tmdb_id, name in with_tmdb.items():
            first, surname = split_name(name)
            data.append((first, surname, tmdb_id, "tmdb"))
        execute_values(cur, """
            INSERT INTO people(first_name, surname, tmdb_id, source) VALUES %s
            ON CONFLICT (tmdb_id) DO UPDATE SET
                first_name = EXCLUDED.first_name,
                surname = EXCLUDED.surname
        """, data, page_size=1000)

    cur.execute("SELECT tmdb_id, peopleid FROM people WHERE tmdb_id IS NOT NULL")
    by_tmdb = {tid: pid for tid, pid in cur.fetchall()}

    cur.execute("SELECT lower(full_name), peopleid FROM people")
    by_name = {name: pid for name, pid in cur.fetchall()}
    missing = []
    for key, name in without_tmdb.items():
        if key not in by_name:
            first, surname = split_name(name)
            missing.append((first, surname, "wikidata"))
    if missing:
        execute_values(cur, """
            INSERT INTO people(first_name, surname, source) VALUES %s
        """, missing, page_size=1000)
        cur.execute("SELECT lower(full_name), peopleid FROM people")
        by_name = {name: pid for name, pid in cur.fetchall()}
    return by_tmdb, by_name


def upsert_credits(cur, rows, movie_ids, by_tmdb, by_name):
    data = []
    for r in rows:
        mid = movie_ids[(r["source"], r["external_id"])]
        for p in r["directors"]:
            pid = by_tmdb.get(int(p["id"])) if p.get("id") else by_name.get(clean_key(p.get("name", "")))
            if pid:
                data.append((mid, pid, "D", None, None))
        for p in r["actors"]:
            pid = by_tmdb.get(int(p["id"])) if p.get("id") else by_name.get(clean_key(p.get("name", "")))
            if pid:
                data.append((mid, pid, "A", p.get("character"), p.get("order")))
    # De-duplicate the conflict key; keep the first (best ordered) actor row.
    dedup = {}
    for row in data:
        dedup.setdefault(row[:3], row)
    execute_values(cur, """
        INSERT INTO credits(movieid, peopleid, credited_as, character_name, credit_order)
        VALUES %s
        ON CONFLICT (movieid, peopleid, credited_as) DO UPDATE SET
            character_name = COALESCE(EXCLUDED.character_name, credits.character_name),
            credit_order = COALESCE(EXCLUDED.credit_order, credits.credit_order)
    """, list(dedup.values()), page_size=2000)
    return len(dedup)


def upsert_alt_titles(cur, rows, movie_ids):
    data = []
    for r in rows:
        mid = movie_ids[(r["source"], r["external_id"])]
        for title in {t for t in r["alt_titles"] if t}:
            data.append((mid, title[:300]))
    if data:
        execute_values(cur, """
            INSERT INTO alt_titles(movieid, title) VALUES %s
            ON CONFLICT (movieid, title) DO NOTHING
        """, data, page_size=2000)


def pick_movies(cur, genres, avoid, limit, offset, min_votes=30):
    cur.execute("""
        SELECT m.movieid, m.title, count(*) AS shared
        FROM movies m
        JOIN movie_genres mg ON mg.movieid = m.movieid
        JOIN genres g ON g.genre_id = mg.genre_id
        WHERE g.name = ANY(%s)
          AND m.vote_count IS NOT NULL AND m.vote_count >= %s
          AND m.source <> 'filmdb'
          AND NOT (m.movieid = ANY(%s))
        GROUP BY m.movieid, m.title
        ORDER BY max(m.vote_count) DESC NULLS LAST, m.movieid
        LIMIT %s OFFSET %s
    """, (genres, min_votes, list(avoid), limit, offset))
    return [r[0] for r in cur.fetchall()]


def generate_users(cur):
    random.seed(213)
    users, feedback = [], []
    usernames = []
    idx = 0
    for profile in PROFILES:
        for suffix in ("A", "B"):
            username = f"{profile[0]}_{suffix.lower()}"
            display = f"{profile[1]} {suffix}"
            users.append((username, display, profile[2], True))
            usernames.append((username, profile[3], profile[4], idx))
            idx += 1

    # Three cold-start users and three negative-only users.
    for i, name in enumerate(["Nora Cold", "Oscar New", "Priya Fresh"]):
        users.append((f"cold_{i+1}", name, None, True))
    for i, name in enumerate(["Quinn Critical", "Rita Skeptic", "Sam Hater"]):
        users.append((f"negonly_{i+1}", name, None, True))

    execute_values(cur, """
        INSERT INTO users(username, display_name, country_code, is_synthetic)
        VALUES %s
        ON CONFLICT (username) DO UPDATE SET
            display_name = EXCLUDED.display_name,
            country_code = EXCLUDED.country_code
    """, users)
    cur.execute("SELECT username, user_id FROM users")
    user_ids = {u: uid for u, uid in cur.fetchall()}

    movie_titles = {}
    for username, genres, dislike_genres, order in usernames:
        uid = user_ids[username]
        picked = pick_movies(cur, genres, [], 120, (order * 17) % 60)
        if len(picked) < 15:
            picked += pick_movies(cur, genres, picked, 30, 0, min_votes=0)
        likes = list(dict.fromkeys(picked))[:15]
        dislikes = pick_movies(cur, dislike_genres, likes, 5, order % 20, min_votes=20)
        if len(likes) < 10:
            likes += pick_movies(cur, genres + dislike_genres, likes, 15 - len(likes), 0, min_votes=0)
        for i, mid in enumerate(likes):
            feedback.append((uid, mid, 1, "seed", i in (3, 8, 13)))
        for mid in dislikes:
            if mid not in likes:
                feedback.append((uid, mid, -1, "seed", False))

    for i in range(1, 4):
        uid = user_ids[f"negonly_{i}"]
        dislikes = pick_movies(cur, ["Horror", "War"], [], 8, i * 7, min_votes=20)
        for mid in dislikes:
            feedback.append((uid, mid, -1, "seed", False))

    # De-duplicate (user, movie) keeping a like if it exists.
    dedup = {}
    for row in feedback:
        key = (row[0], row[1])
        if key not in dedup or row[2] > dedup[key][2]:
            dedup[key] = row
    feedback = list(dedup.values())

    execute_values(cur, """
        INSERT INTO feedback(user_id, movieid, sentiment, source, is_test)
        VALUES %s
        ON CONFLICT (user_id, movieid) DO UPDATE SET
            sentiment = EXCLUDED.sentiment,
            source = EXCLUDED.source,
            is_test = EXCLUDED.is_test
    """, feedback, page_size=1000)

    cur.execute("SELECT movieid, title FROM movies")
    movie_titles = dict(cur.fetchall())

    with (DATA_DIR / "users.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["username", "display_name", "country_code", "is_synthetic"])
        w.writerows(users)
    with (DATA_DIR / "feedback.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["username", "movieid", "title", "sentiment", "is_test"])
        uid_name = {v: k for k, v in user_ids.items()}
        for uid, mid, sent, source, is_test in feedback:
            w.writerow([uid_name[uid], mid, movie_titles.get(mid, ""), sent, is_test])
    return len(users), len(feedback), sum(1 for f in feedback if f[4])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", action="store_true", help="rebuild new_movies.csv first")
    parser.add_argument("--refresh", action="store_true", help="re-download raw datasets")
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    args = parser.parse_args()

    rows = load_new_movies(args.build, args.refresh)
    conn = psycopg2.connect(args.dsn)
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            extra_countries, code_map = ensure_countries(cur, rows)
            genre_ids = ensure_genres(cur, rows)
            movie_ids = upsert_movies(cur, rows)
            upsert_movie_countries(cur, rows, movie_ids, code_map)
            upsert_movie_genres(cur, rows, movie_ids, genre_ids)
            by_tmdb, by_name = upsert_people(cur, rows)
            credits = upsert_credits(cur, rows, movie_ids, by_tmdb, by_name)
            upsert_alt_titles(cur, rows, movie_ids)
            n_users, n_feedback, n_test = generate_users(cur)
            cur.execute("REFRESH MATERIALIZED VIEW movie_features")
            cur.execute("""
                SELECT (SELECT count(*) FROM movies),
                       (SELECT count(*) FROM movies WHERE source <> 'filmdb'),
                       (SELECT count(*) FROM people),
                       (SELECT count(*) FROM credits),
                       (SELECT count(*) FROM genres),
                       (SELECT count(*) FROM movie_genres),
                       (SELECT count(*) FROM countries),
                       (SELECT count(*) FROM users),
                       (SELECT count(*) FROM feedback),
                       (SELECT count(*) FROM feedback WHERE is_test)
            """)
            counts = cur.fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    report = dict(zip(
        ["movies", "new_movies", "people", "credits", "genres", "movie_genres",
         "countries", "users", "feedback", "test_feedback"], counts))
    report.update({"extra_countries_added": extra_countries, "credits_from_new_movies": credits,
                   "generated_users": n_users, "generated_feedback": n_feedback,
                   "held_out_likes": n_test})
    (DATA_DIR / "load_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
