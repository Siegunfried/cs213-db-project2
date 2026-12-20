#!/usr/bin/env python3
"""Import the original SQLite FilmDB dump into the enhanced PostgreSQL schema.

The dump contains SQLite-specific ``E'...'`` string literals with backslash
escapes (not accepted by PostgreSQL) and a few historical inconsistencies.
This loader parses the INSERT statements itself, cleans those literals, and
loads the rows with idempotent upserts.

Usage:
    python load_filmdb.py [--dump PATH] [--dsn DSN]

Default dump: ../05_数据与代码/filmdb.sql relative to the course folder.
The script can be run repeatedly; ON CONFLICT DO NOTHING prevents duplicates.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

PROJECT_DIR = Path(__file__).resolve().parent
COURSE_DIR = PROJECT_DIR.parent


def _find_default_dump() -> Path:
    """Locate the course FilmDB dump in both the old and moved layouts."""
    env = os.environ.get("FILMDB_DUMP")
    candidates = []
    if env:
        candidates.append(Path(env).expanduser())
    candidates.extend([
        COURSE_DIR / "05_数据与代码" / "filmdb.sql",
        COURSE_DIR.parent / "SUSTech_Tools" / "课程资料" / "CS213_数据库原理"
        / "05_数据与代码" / "filmdb.sql",
        Path.home() / "Desktop" / "SUSTech_Tools" / "课程资料"
        / "CS213_数据库原理" / "05_数据与代码" / "filmdb.sql",
    ])
    for path in candidates:
        if path.exists():
            return path
    return candidates[1]


DEFAULT_DUMP = _find_default_dump()
DEFAULT_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2")
DATA_DIR = PROJECT_DIR / "data"

INSERT_RE = re.compile(r"^INSERT INTO ([A-Za-z_][A-Za-z0-9_]*) VALUES\((.*)\);\s*$")


def parse_values(text: str) -> list:
    """Parse the parenthesised value list of one SQLite INSERT statement."""
    values: list = []
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if text[i] == "'":
            val, i = _read_quoted(text, i + 1, escaped=False)
            values.append(val)
        elif text[i] in "Ee" and i + 1 < n and text[i + 1] == "'":
            val, i = _read_quoted(text, i + 2, escaped=True)
            values.append(val)
        else:
            start = i
            while i < n and text[i] != ",":
                i += 1
            token = text[start:i].strip()
            if token.upper() == "NULL":
                values.append(None)
            elif re.fullmatch(r"[+-]?\d+", token):
                values.append(int(token))
            elif re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?", token):
                values.append(float(token))
            else:
                values.append(token)
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i < n and text[i] == ",":
            i += 1
    return values


def _read_quoted(text: str, i: int, escaped: bool) -> tuple[str, int]:
    out: list[str] = []
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            if i + 1 < n and text[i + 1] == "'":  # SQL doubled quote
                out.append("'")
                i += 2
                continue
            return "".join(out), i + 1
        if escaped and ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            mapping = {"n": " ", "r": " ", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
            out.append(mapping.get(nxt, nxt))
            i += 2
            continue
        if ord(ch) < 32 and ch not in "\t":
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    raise ValueError("unterminated string literal")


def clean_text(value):
    if isinstance(value, str):
        return value.replace("\x00", "").strip()
    return value


def load_rows(dump_path: Path):
    tables: dict[str, list[list]] = {}
    cleaned_e_strings = 0
    skipped = 0
    with dump_path.open(encoding="utf-8", errors="replace") as fh:
        for line_no, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.startswith("INSERT INTO "):
                continue
            match = INSERT_RE.match(line)
            if not match:
                skipped += 1
                continue
            table, payload = match.group(1), match.group(2)
            try:
                values = parse_values(payload)
            except ValueError as exc:
                print(f"WARN line {line_no}: {exc}; skipped", file=sys.stderr)
                skipped += 1
                continue
            if ",E'" in line or "\\n" in line:
                cleaned_e_strings += 1
            tables.setdefault(table, []).append([clean_text(v) for v in values])
    return tables, cleaned_e_strings, skipped


def upsert(cur, sql: str, rows: list[tuple], page_size: int = 1000):
    if rows:
        execute_values(cur, sql, rows, page_size=page_size)


def set_sequence(cur, table: str, column: str):
    cur.execute(
        f"SELECT setval(pg_get_serial_sequence(%s, %s), "
        f"COALESCE((SELECT max({column}) FROM {table}), 0) + 1, false)",
        (table, column),
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dump", type=Path, default=DEFAULT_DUMP)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    args = parser.parse_args()

    if not args.dump.exists():
        print(f"Dump not found: {args.dump}", file=sys.stderr)
        return 2

    tables, cleaned_e_strings, skipped = load_rows(args.dump)
    DATA_DIR.mkdir(exist_ok=True)

    conn = psycopg2.connect(args.dsn)
    conn.autocommit = False
    report = {"dump": str(args.dump), "cleaned_e_strings": cleaned_e_strings, "unparsed_lines": skipped}

    try:
        with conn.cursor() as cur:
            # Countries first (FK target for movies).
            countries = [tuple(r[:3]) for r in tables.get("countries", [])]
            upsert(cur, """
                INSERT INTO countries(country_code, country_name, continent)
                VALUES %s
                ON CONFLICT (country_code) DO UPDATE
                  SET country_name = EXCLUDED.country_name,
                      continent = EXCLUDED.continent
            """, countries)
            report["countries"] = len(countries)

            # Movies: country moves to movie_countries.
            movie_rows = []
            movie_country_rows = []
            for r in tables.get("movies", []):
                movieid, title, country, year, runtime = (r + [None] * 5)[:5]
                if not movieid or not title or not year:
                    continue
                runtime_val = int(runtime) if runtime is not None else None
                if runtime_val is not None and not (1 <= runtime_val <= 600):
                    runtime_val = None
                movie_rows.append((int(movieid), clean_text(title), int(year),
                                   runtime_val, "filmdb"))
                if country:
                    movie_country_rows.append((int(movieid), str(country).lower(), True))
            upsert(cur, """
                INSERT INTO movies(movieid, title, release_year, runtime, source)
                VALUES %s
                ON CONFLICT (movieid) DO NOTHING
            """, movie_rows)
            upsert(cur, """
                INSERT INTO movie_countries(movieid, country_code, is_primary)
                VALUES %s
                ON CONFLICT (movieid, country_code) DO NOTHING
            """, movie_country_rows)
            report["movies"] = len(movie_rows)
            report["movie_countries"] = len(movie_country_rows)

            # People.
            people_rows = []
            for r in tables.get("people", []):
                peopleid, first_name, surname, born, died, gender = (r + [None] * 6)[:6]
                if not peopleid:
                    continue
                first_name = clean_text(first_name) or None
                surname = clean_text(surname) or ""
                gender = (gender or "?").upper()[:1]
                if gender not in ("M", "F", "?"):
                    gender = "?"
                people_rows.append((int(peopleid), first_name, surname,
                                    int(born) if born is not None else None,
                                    int(died) if died is not None else None, gender, "filmdb"))
            upsert(cur, """
                INSERT INTO people(peopleid, first_name, surname, born, died, gender, source)
                VALUES %s
                ON CONFLICT (peopleid) DO NOTHING
            """, people_rows)
            report["people"] = len(people_rows)

            credits_rows = [tuple(r[:3]) for r in tables.get("credits", []) if len(r) >= 3]
            credits_rows = [(int(m), int(p), str(c)[:1]) for m, p, c in credits_rows]
            upsert(cur, """
                INSERT INTO credits(movieid, peopleid, credited_as)
                VALUES %s
                ON CONFLICT (movieid, peopleid, credited_as) DO NOTHING
            """, credits_rows)
            report["credits"] = len(credits_rows)

            alt_rows = []
            for r in tables.get("alt_titles", []):
                titleid, movieid, title = (r + [None] * 4)[:3]
                if titleid is None or title is None:
                    continue
                title = clean_text(str(title))[:300]
                alt_rows.append((int(titleid), int(movieid) if movieid is not None else None, title))
            upsert(cur, """
                INSERT INTO alt_titles(titleid, movieid, title)
                VALUES %s
                ON CONFLICT (titleid) DO NOTHING
            """, alt_rows)
            report["alt_titles"] = len(alt_rows)

            ff_rows = [tuple(r[:2]) for r in tables.get("films_francais", [])]
            upsert(cur, """
                INSERT INTO films_francais(titre, annee) VALUES %s
                ON CONFLICT (titre, annee) DO NOTHING
            """, ff_rows)
            report["films_francais"] = len(ff_rows)

            merge_rows = [tuple(r[:2]) for r in tables.get("merge_people", [])]
            upsert(cur, """
                INSERT INTO person_merges(id, should_be_id) VALUES %s
                ON CONFLICT (id) DO NOTHING
            """, merge_rows)
            report["person_merges"] = len(merge_rows)

            members = [tuple(r[:3]) for r in tables.get("forum_members", [])]
            upsert(cur, """
                INSERT INTO forum_members(memberid, name, registered) VALUES %s
                ON CONFLICT (memberid) DO NOTHING
            """, members)
            topics = [tuple(r[:4]) for r in tables.get("forum_topics", [])]
            upsert(cur, """
                INSERT INTO forum_topics(topicid, post_date, memberid, message) VALUES %s
                ON CONFLICT (topicid) DO NOTHING
            """, topics)
            posts = [tuple(r[:6]) for r in tables.get("forum_posts", [])]
            upsert(cur, """
                INSERT INTO forum_posts(topicid, postid, post_date, memberid, ancestry, message)
                VALUES %s
                ON CONFLICT (postid) DO NOTHING
            """, posts)
            report["forum_members"] = len(members)
            report["forum_topics"] = len(topics)
            report["forum_posts"] = len(posts)

            # Remove exact FilmDB duplicates (same case-insensitive title,
            # year and country set) by merging the higher id into the lower id.
            cur.execute("""
                WITH groups AS (
                    SELECT lower(trim(title)) AS k, release_year,
                           array_agg(movieid ORDER BY movieid) AS ids
                    FROM movies WHERE source = 'filmdb'
                    GROUP BY 1, 2 HAVING count(*) > 1
                ), pairs AS (
                    SELECT ids[1] AS keep, unnest(ids[2:]) AS drop
                    FROM groups
                )
                SELECT keep, drop FROM pairs p
                WHERE (SELECT array_agg(country_code ORDER BY country_code)
                       FROM movie_countries WHERE movieid = p.keep)
                   IS NOT DISTINCT FROM
                      (SELECT array_agg(country_code ORDER BY country_code)
                       FROM movie_countries WHERE movieid = p.drop)
            """)
            merged = cur.fetchall()
            for keep, drop in merged:
                cur.execute("""INSERT INTO movie_countries(movieid, country_code, is_primary)
                               SELECT %s, country_code, is_primary FROM movie_countries WHERE movieid=%s
                               ON CONFLICT DO NOTHING""", (keep, drop))
                cur.execute("""INSERT INTO movie_genres(movieid, genre_id)
                               SELECT %s, genre_id FROM movie_genres WHERE movieid=%s
                               ON CONFLICT DO NOTHING""", (keep, drop))
                cur.execute("""INSERT INTO credits(movieid, peopleid, credited_as, character_name, credit_order)
                               SELECT %s, peopleid, credited_as, character_name, credit_order
                               FROM credits WHERE movieid=%s
                               ON CONFLICT DO NOTHING""", (keep, drop))
                cur.execute("""INSERT INTO alt_titles(movieid, title, language)
                               SELECT %s, title, language FROM alt_titles WHERE movieid=%s
                               ON CONFLICT DO NOTHING""", (keep, drop))
                cur.execute("""DELETE FROM feedback d USING feedback k
                               WHERE d.movieid=%s AND k.movieid=%s AND d.user_id=k.user_id""",
                            (drop, keep))
                cur.execute("UPDATE feedback SET movieid=%s WHERE movieid=%s", (keep, drop))
                cur.execute("DELETE FROM movies WHERE movieid=%s", (drop,))
            report["merged_filmdb_duplicates"] = len(merged)

            for table, col in [
                ("movies", "movieid"), ("people", "peopleid"),
                ("alt_titles", "titleid"), ("users", "user_id"),
                ("genres", "genre_id"),
            ]:
                set_sequence(cur, table, col)

            cur.execute("REFRESH MATERIALIZED VIEW movie_features")

            # Export the FilmDB title/year index for de-duplication by
            # generate_data.py when the DB is not available.
            cur.execute("""
                SELECT m.movieid, m.title, m.release_year,
                       COALESCE(string_agg(mc.country_code, '|' ORDER BY mc.country_code), '')
                FROM movies m
                LEFT JOIN movie_countries mc ON mc.movieid = m.movieid
                WHERE m.source = 'filmdb'
                GROUP BY m.movieid, m.title, m.release_year
                ORDER BY m.movieid
            """)
            with (DATA_DIR / "filmdb_movies.csv").open("w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(["movieid", "title", "release_year", "countries"])
                writer.writerows(cur.fetchall())

            cur.execute("""
                SELECT (SELECT count(*) FROM movies),
                       (SELECT count(*) FROM people),
                       (SELECT count(*) FROM credits),
                       (SELECT count(*) FROM countries),
                       (SELECT count(*) FROM movie_countries)
            """)
            counts = cur.fetchone()
            report["db_counts"] = dict(zip(
                ["movies", "people", "credits", "countries", "movie_countries"], counts))

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    (DATA_DIR / "filmdb_load_report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
