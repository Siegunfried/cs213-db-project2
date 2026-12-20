#!/usr/bin/env python3
"""Backfill genres / descriptions / ratings for the original FilmDB rows.

The TMDb 5000 dump contains 4,803 movies; about 2,000 of them are the same
movies as the course FilmDB and were skipped when ``build_dataset.py`` built
the "new movies" file.  Those rows are still useful: they can enrich the
9,202 legacy FilmDB movies that currently have no genres or descriptions.

This script:

1. downloads the two TMDb CSV files into ``data/raw/tmdb`` (if needed);
2. matches TMDb rows to ``data/filmdb_movies.csv`` by normalised title + year;
3. writes ``data/tmdb_backfill.csv`` with one row per matched FilmDB movie;
4. optionally imports the CSV into a staging table ``tmdb_backfill``, updates
   empty movie metadata, inserts missing genres, and refreshes the feature
   views.

Usage:
    python backfill_tmdb.py --build
    python backfill_tmdb.py --import
    python backfill_tmdb.py --all
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import unicodedata
import urllib.request
from collections import defaultdict
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
RAW_DIR = DATA_DIR / "raw" / "tmdb"
FILMDB_CSV = DATA_DIR / "filmdb_movies.csv"
OUT_CSV = DATA_DIR / "tmdb_backfill.csv"
REPORT_JSON = DATA_DIR / "tmdb_backfill_report.json"
DEFAULT_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2"
)

TMDB_MOVIES_URL = ("https://cdn.jsdelivr.net/gh/carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis"
                   "@master/BaseDeDatos/tmdb_5000_movies.csv")
TMDB_CREDITS_URL = ("https://gh-proxy.com/https://raw.githubusercontent.com/carmengcm/"
                    "TMDB_5000_Movie_Dataset_PythonAnalysis/master/BaseDeDatos/tmdb_5000_credits.csv")

GENRE_SYNONYMS = {
    "science fiction": "Science Fiction", "sci-fi": "Science Fiction",
    "tv movie": "TV Movie", "film-noir": "Film-Noir", "film noir": "Film-Noir",
    "historical": "History", "history": "History", "biographical": "Biography",
    "biopic": "Biography", "musical": "Music", "animated": "Animation",
    "animation": "Animation", "documentary": "Documentary",
}


def norm_title(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z㐀-鿿]+", "", text)


def canonical_genre(name: str) -> str:
    name = re.sub(r"\s+", " ", (name or "").strip())
    name = re.sub(r"\s+(film|movie)$", "", name, flags=re.I)
    low = name.lower()
    if low in GENRE_SYNONYMS:
        return GENRE_SYNONYMS[low]
    return " ".join(w.capitalize() if w.islower() else w for w in name.split())


def parse_json(text, default):
    try:
        return json.loads(text) if text else default
    except (ValueError, TypeError):
        return default


def download(url: str, dest: Path):
    if dest.exists() and dest.stat().st_size > 0:
        return
    print(f"downloading {url} -> {dest}", flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as src, dest.open("wb") as out:
        while True:
            chunk = src.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)


def load_filmdb_index():
    index = {}
    with FILMDB_CSV.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            index[(norm_title(row["title"]), int(row["release_year"]))] = int(row["movieid"])
    return index


def build():
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    movies_path = RAW_DIR / "tmdb_5000_movies.csv"
    credits_path = RAW_DIR / "tmdb_5000_credits.csv"
    download(TMDB_MOVIES_URL, movies_path)
    download(TMDB_CREDITS_URL, credits_path)
    filmdb = load_filmdb_index()

    credits = {}
    with credits_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            credits[row["movie_id"]] = row

    candidates = defaultdict(list)
    with movies_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            release = (row.get("release_date") or "").strip()
            if len(release) < 4 or not release[:4].isdigit():
                continue
            year = int(release[:4])
            title = (row.get("title") or "").strip()
            original = (row.get("original_title") or "").strip()
            movieid = filmdb.get((norm_title(title), year))
            if movieid is None and original:
                movieid = filmdb.get((norm_title(original), year))
            if movieid is None:
                continue
            candidates[movieid].append((row, credits.get(row.get("id", ""), {})))

    rows = []
    for movieid, items in candidates.items():
        # Prefer the TMDb row with the largest vote count and a description.
        items.sort(key=lambda x: (
            int(float(x[0].get("vote_count") or 0)),
            bool((x[0].get("overview") or "").strip()),
        ), reverse=True)
        row, cred = items[0]
        genres = sorted({canonical_genre(g.get("name", ""))
                         for g in parse_json(row.get("genres"), []) if g.get("name")})
        countries = []
        for c in parse_json(row.get("production_countries"), []):
            code = (c.get("iso_3166_1") or "").lower()
            if len(code) == 2 and code.isalpha():
                countries.append({"code": code, "name": c.get("name") or code.upper()})
        cast = parse_json(cred.get("cast"), [])
        actors = []
        for c in sorted(cast, key=lambda x: x.get("order", 10**6))[:8]:
            name = (c.get("name") or "").strip()
            if name:
                actors.append({"id": c.get("id"), "name": name})
        directors = []
        for c in parse_json(cred.get("crew"), []):
            if c.get("job") == "Director" and (c.get("name") or "").strip():
                directors.append({"id": c.get("id"), "name": c["name"].strip()})
        directors = list({d["id"]: d for d in directors}.values())[:3]
        runtime = row.get("runtime")
        rows.append({
            "movieid": movieid,
            "tmdb_id": row.get("id", ""),
            "title": (row.get("title") or "").strip(),
            "release_year": int((row.get("release_date") or "0")[:4]) if (row.get("release_date") or "")[:4].isdigit() else "",
            "overview": (row.get("overview") or "").strip(),
            "rating": row.get("vote_average") or "",
            "vote_count": row.get("vote_count") or "",
            "popularity": row.get("popularity") or "",
            "runtime": runtime if runtime not in (None, "", "0") else "",
            "genres": genres,
            "countries": countries,
            "directors": directors,
            "actors": actors,
        })

    rows.sort(key=lambda r: r["movieid"])
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for r in rows:
            out = dict(r)
            for key in ("genres", "countries", "directors", "actors"):
                out[key] = json.dumps(out[key], ensure_ascii=False)
            writer.writerow(out)

    stats = {
        "tmdb_duplicate_candidates": sum(len(v) for v in candidates.values()),
        "matched_filmdb_movies": len(rows),
        "with_overview": sum(1 for r in rows if r["overview"]),
        "with_genres": sum(1 for r in rows if r["genres"]),
        "with_cast": sum(1 for r in rows if r["actors"]),
        "with_director": sum(1 for r in rows if r["directors"]),
    }
    REPORT_JSON.write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    print(f"wrote {OUT_CSV}")


def import_rows():
    if not OUT_CSV.exists():
        raise SystemExit("run --build first")
    rows = []
    with OUT_CSV.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            for key in ("genres", "countries", "directors", "actors"):
                r[key] = json.loads(r[key] or "[]")
            rows.append(r)

    conn = psycopg2.connect(DEFAULT_DSN)
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS tmdb_backfill (
                movieid    integer PRIMARY KEY REFERENCES movies(movieid) ON DELETE CASCADE,
                tmdb_id    text,
                overview   text,
                rating     numeric(3,1),
                vote_count integer,
                popularity numeric(12,3),
                runtime    smallint,
                genres     jsonb NOT NULL DEFAULT '[]'::jsonb,
                countries  jsonb NOT NULL DEFAULT '[]'::jsonb,
                directors  jsonb NOT NULL DEFAULT '[]'::jsonb,
                actors     jsonb NOT NULL DEFAULT '[]'::jsonb,
                imported_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        cur.execute("TRUNCATE tmdb_backfill")
        execute_values(cur, """
            INSERT INTO tmdb_backfill(movieid, tmdb_id, overview, rating,
                vote_count, popularity, runtime, genres, countries,
                directors, actors)
            VALUES %s
        """, [(
            int(r["movieid"]), r["tmdb_id"] or None, r["overview"] or None,
            float(r["rating"]) if r["rating"] else None,
            int(float(r["vote_count"])) if r["vote_count"] else None,
            float(r["popularity"]) if r["popularity"] else None,
            int(float(r["runtime"])) if r["runtime"] else None,
            json.dumps(r["genres"], ensure_ascii=False),
            json.dumps(r["countries"], ensure_ascii=False),
            json.dumps(r["directors"], ensure_ascii=False),
            json.dumps(r["actors"], ensure_ascii=False),
        ) for r in rows], page_size=1000)

        # Fill only empty metadata; do not overwrite the course dump values.
        cur.execute("""
            UPDATE movies m
            SET overview = COALESCE(NULLIF(m.overview, ''), b.overview),
                rating = COALESCE(m.rating, b.rating),
                vote_count = COALESCE(m.vote_count, b.vote_count),
                popularity = COALESCE(m.popularity, b.popularity),
                runtime = COALESCE(m.runtime, b.runtime)
            FROM tmdb_backfill b
            WHERE b.movieid = m.movieid
        """)

        # Insert genres and link them.  Unknown genre names are added once.
        genre_names = sorted({g for r in rows for g in r["genres"] if g})
        execute_values(cur, """
            INSERT INTO genres(name) VALUES %s
            ON CONFLICT (name) DO NOTHING
        """, [(g,) for g in genre_names])
        cur.execute("SELECT genre_id, name FROM genres")
        gid = {name: genre_id for genre_id, name in cur.fetchall()}
        links = []
        for r in rows:
            for g in r["genres"]:
                if g in gid:
                    links.append((int(r["movieid"]), gid[g]))
        execute_values(cur, """
            INSERT INTO movie_genres(movieid, genre_id) VALUES %s
            ON CONFLICT (movieid, genre_id) DO NOTHING
        """, links, page_size=5000)

        cur.execute("REFRESH MATERIALIZED VIEW movie_features")
        cur.execute("REFRESH MATERIALIZED VIEW item_similarity")
        cur.execute("ANALYZE movies")
        cur.execute("ANALYZE movie_genres")
        conn.commit()

        cur.execute("""
            SELECT count(*) FILTER (WHERE overview IS NOT NULL AND overview <> '') AS with_desc,
                   count(*) FILTER (WHERE movieid IN (SELECT movieid FROM movie_genres)) AS with_genre,
                   count(*) AS total
            FROM movies WHERE source = 'filmdb'
        """)
        print("FilmDB coverage after backfill:", cur.fetchone())
    conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--import", dest="do_import", action="store_true")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    if args.all or not (args.build or args.do_import):
        build()
        import_rows()
    else:
        if args.build:
            build()
        if args.do_import:
            import_rows()


if __name__ == "__main__":
    main()
