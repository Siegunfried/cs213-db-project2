#!/usr/bin/env python3
"""Rule/template based natural-language -> SQL interface (optional part).

Supports English and Chinese questions covering filters, earliest/latest,
actor/director joins, grouped statistics, and combined conditions.  Every
answer is produced by executing SQL against the PostgreSQL database; the SQL
and the result table are printed.

Usage:
    python nlq.py "The earliest Chinese movie"
    python nlq.py "葛优在冯小刚导演的哪些电影里出演过"
    python nlq.py --demo           # run all built-in examples, save JSON
    python nlq.py --interactive    # small REPL
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

import psycopg2
from psycopg2.extras import RealDictCursor

PROJECT_DIR = Path(__file__).resolve().parent
RESULTS = PROJECT_DIR / "results"
DEFAULT_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:5433/cs213p2")

PERSON_ALIASES = {
    "冯小刚": "Feng Xiaogang", "葛优": "Ge You", "张艺谋": "Zhang Yimou",
    "周星驰": "Stephen Chow", "成龙": "Jackie Chan", "刘德华": "Andy Lau",
    "梁朝伟": "Tony Leung", "章子怡": "Zhang Ziyi", "吴京": "Wu Jing",
    "陈凯歌": "Chen Kaige", "李安": "Ang Lee", "王家卫": "Wong Kar-wai",
}
GENRE_ALIASES = {
    "动作": "Action", "喜剧": "Comedy", "科幻": "Science Fiction",
    "爱情": "Romance", "剧情": "Drama", "恐怖": "Horror", "犯罪": "Crime",
    "动画": "Animation", "战争": "War", "历史": "History", "惊悚": "Thriller",
    "悬疑": "Mystery", "冒险": "Adventure", "奇幻": "Fantasy",
    "家庭": "Family", "音乐": "Music", "纪录片": "Documentary",
}
GENRE_WORDS = {
    "action": "Action", "comedy": "Comedy", "science fiction": "Science Fiction",
    "sci-fi": "Science Fiction", "romance": "Romance", "drama": "Drama",
    "horror": "Horror", "crime": "Crime", "animation": "Animation",
    "animated": "Animation", "war": "War", "history": "History",
    "thriller": "Thriller", "mystery": "Mystery", "adventure": "Adventure",
    "fantasy": "Fantasy", "family": "Family", "music": "Music",
    "documentary": "Documentary",
}
COUNTRY_WORDS = {
    "chinese": ["cn", "hk", "tw"], "china": ["cn", "hk", "tw"], "中国": ["cn", "hk", "tw"],
    "华语": ["cn", "hk", "tw"], "hong kong": ["hk"], "香港": ["hk"],
    "taiwan": ["tw"], "台湾": ["tw"], "american": ["us"], "usa": ["us"],
    "united states": ["us"], "美国": ["us"], "japanese": ["jp"], "日本": ["jp"],
    "korean": ["kr"], "韩国": ["kr"], "french": ["fr"], "法国": ["fr"],
}


class NLQ:
    def __init__(self, conn):
        self.conn = conn
        self.cur = conn.cursor(cursor_factory=RealDictCursor)

    def person(self, text: str) -> str:
        text = (text or "").strip().strip('"').strip("'").strip('.,!?;:。！？；：')
        alias = PERSON_ALIASES.get(text)
        if alias:
            return alias
        self.cur.execute("""
            SELECT full_name FROM people
            WHERE lower(full_name) = lower(%s) OR lower(full_name) LIKE lower(%s)
            ORDER BY (lower(full_name) = lower(%s)) DESC, peopleid
            LIMIT 1
        """, (text, f"%{text}%", text))
        row = self.cur.fetchone()
        return row["full_name"] if row else text

    def genre(self, text: str) -> str:
        text = (text or "").strip()
        name = GENRE_ALIASES.get(text) or GENRE_WORDS.get(text.lower()) or text
        self.cur.execute("SELECT name FROM genres WHERE lower(name) = lower(%s) LIMIT 1", (name,))
        row = self.cur.fetchone()
        return row["name"] if row else name

    def countries(self, text: str):
        low = (text or "").lower()
        for key, codes in COUNTRY_WORDS.items():
            if key in low:
                return codes
        return None

    # ------------------------------------------------------------------
    def parse(self, q: str):
        raw = q.strip()
        low = raw.lower()

        # 1. earliest / latest Chinese movie
        if re.search(r"(earliest|oldest|最早|最老)", low) and re.search(
                r"(chinese|china|中国|华语)", low):
            return self._earliest_chinese("ASC")
        if re.search(r"(latest|newest|最近|最新|最晚)", low) and re.search(
                r"(chinese|china|中国|华语)", low):
            return self._earliest_chinese("DESC")

        # 2. actor in films directed by a director
        m = re.search(r"films? directed by (.+?)\s+(?:has|did|in which)\s+(.+?)\s+"
                      r"(?:appeared|starred|acted)", raw, re.I)
        if m:
            return self._actor_in_director(m.group(1), m.group(2))
        m = re.search(r"(.+?)(?:在|出演过)(.+?)(?:导演|执导)的.*?(?:出演|主演|参演)", raw)
        if m:
            return self._actor_in_director(m.group(2), m.group(1))

        # 3. director filmography
        m = re.search(r"(?:films?|movies?)\s+directed by\s+(.+)$", raw, re.I)
        if m:
            return self._by_director(m.group(1))
        m = re.search(r"(.+?)(?:导演|执导)的(?:电影|影片|片子)", raw)
        if m:
            return self._by_director(m.group(1))

        # 4. actor filmography
        m = re.search(r"(?:films?|movies?)\s+(?:starring|with|acted by)\s+(.+)$", raw, re.I)
        if m:
            return self._by_actor(m.group(1))
        m = re.search(r"(.+?)(?:主演|出演|参演)的(?:电影|影片|片子)", raw)
        if m:
            return self._by_actor(m.group(1))

        # 5. grouped statistics
        if re.search(r"(how many|count|多少|数量).*(country|国家)", low):
            return self._count_by_country()
        if re.search(r"(top|most|最多|排名).*(genre|类型)", low):
            return self._top_genres()

        # 6. runtime filter
        m = re.search(r"(?:longer than|over|超过|长于)\s*(\d+)\s*(?:minutes|分钟)?", low)
        if m:
            return self._longer_than(int(m.group(1)))

        # 7. title contains
        m = re.search(r"title (?:contains|with)\s+[\"']?(.+?)[\"']?$", raw, re.I)
        if m:
            return self._title_contains(m.group(1))
        m = re.search(r"片名(?:包含|有)(.+)$", raw)
        if m:
            return self._title_contains(m.group(1))

        # 8. year range
        m = re.search(r"between\s+(\d{4})\s+and\s+(\d{4})", low)
        if m:
            return self._year_range(int(m.group(1)), int(m.group(2)))

        # 9. highest rated in a year
        m = re.search(r"(?:highest[- ]rated|best|评分最高).*?(\d{4})", low)
        if m:
            return self._best_of_year(int(m.group(1)))

        # 10. genre + optional country / since-year
        m = re.search(r"(?:since|after|以来|之后)\s*(\d{4})", low)
        min_year = int(m.group(1)) if m else None
        for word, genre in GENRE_WORDS.items():
            if word in low:
                country = self.countries(low)
                return self._by_genre(genre, country, min_year)
        for word, genre in GENRE_ALIASES.items():
            if word in raw:
                country = self.countries(low)
                return self._by_genre(genre, country, min_year)

        # 11. since year + genre handled above; plain since
        m = re.search(r"(?:since|after|以来|之后)\s*(\d{4})", low)
        if m:
            return self._since(int(m.group(1)))

        raise ValueError("Sorry, this question is not covered by the rule templates.")

    # ------------------------------------------------------------------
    def _earliest_chinese(self, order):
        sql = f"""
            SELECT m.movieid, m.title, m.original_title, m.release_year,
                   string_agg(DISTINCT c.country_name, ', ') AS countries
            FROM movies m
            JOIN movie_countries mc ON mc.movieid = m.movieid
            JOIN countries c ON c.country_code = mc.country_code
            WHERE mc.country_code IN ('cn', 'hk', 'tw')
            GROUP BY m.movieid, m.title, m.original_title, m.release_year
            ORDER BY m.release_year {order}, m.title
            LIMIT 1
        """
        return sql, ()

    def _actor_in_director(self, director, actor):
        director, actor = self.person(director), self.person(actor)
        sql = """
            SELECT m.movieid, m.title, m.release_year
            FROM movies m
            JOIN credits cd ON cd.movieid = m.movieid AND cd.credited_as = 'D'
            JOIN people pd ON pd.peopleid = cd.peopleid
            JOIN credits ca ON ca.movieid = m.movieid AND ca.credited_as = 'A'
            JOIN people pa ON pa.peopleid = ca.peopleid
            WHERE pd.full_name ILIKE %s AND pa.full_name ILIKE %s
            ORDER BY m.release_year, m.title
        """
        return sql, (f"%{director}%", f"%{actor}%")

    def _by_director(self, name):
        name = self.person(name)
        sql = """
            SELECT m.movieid, m.title, m.release_year
            FROM movies m
            JOIN credits c ON c.movieid = m.movieid AND c.credited_as = 'D'
            JOIN people p ON p.peopleid = c.peopleid
            WHERE p.full_name ILIKE %s
            ORDER BY m.release_year, m.title
            LIMIT 30
        """
        return sql, (f"%{name}%",)

    def _by_actor(self, name):
        name = self.person(name)
        sql = """
            SELECT m.movieid, m.title, m.release_year
            FROM movies m
            JOIN credits c ON c.movieid = m.movieid AND c.credited_as = 'A'
            JOIN people p ON p.peopleid = c.peopleid
            WHERE p.full_name ILIKE %s
            ORDER BY m.release_year DESC, m.title
            LIMIT 30
        """
        return sql, (f"%{name}%",)

    def _by_genre(self, genre, country, min_year=None):
        genre = self.genre(genre)
        sql = """
            SELECT m.movieid, m.title, m.release_year, m.rating, m.vote_count,
                   string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres
            FROM movies m
            JOIN movie_genres mg ON mg.movieid = m.movieid
            JOIN genres g ON g.genre_id = mg.genre_id
        """
        params = [genre]
        conditions = ["g.name = %s"]
        if country:
            sql += " JOIN movie_countries mc ON mc.movieid = m.movieid"
            conditions.append("mc.country_code = ANY(%s) AND mc.is_primary")
            params.append(country)
        if min_year:
            conditions.append("m.release_year >= %s")
            params.append(min_year)
        sql += " WHERE " + " AND ".join(conditions)
        sql += """
            GROUP BY m.movieid, m.title, m.release_year, m.rating, m.vote_count
            ORDER BY m.vote_count DESC NULLS LAST, m.release_year DESC, m.title
            LIMIT 20
        """
        return sql, tuple(params)

    def _count_by_country(self):
        return """
            SELECT c.country_name, count(DISTINCT mc.movieid) AS movies
            FROM countries c
            JOIN movie_countries mc ON mc.country_code = c.country_code
            GROUP BY c.country_name
            ORDER BY movies DESC, c.country_name
            LIMIT 20
        """, ()

    def _top_genres(self):
        return """
            SELECT g.name AS genre, count(*) AS movies
            FROM genres g
            JOIN movie_genres mg ON mg.genre_id = g.genre_id
            GROUP BY g.name
            ORDER BY movies DESC, g.name
            LIMIT 15
        """, ()

    def _longer_than(self, minutes):
        return """
            SELECT m.movieid, m.title, m.release_year, m.runtime,
                   string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres
            FROM movies m
            LEFT JOIN movie_genres mg ON mg.movieid = m.movieid
            LEFT JOIN genres g ON g.genre_id = mg.genre_id
            WHERE m.runtime > %s
            GROUP BY m.movieid, m.title, m.release_year, m.runtime
            ORDER BY m.runtime DESC, m.title
            LIMIT 20
        """, (minutes,)

    def _title_contains(self, text):
        text = text.strip().strip('"').strip("'").strip('.,!?;:。！？；：')
        text = re.sub(r'(?:的)?(?:电影|影片|片子)$', '', text).strip()
        return """
            SELECT m.movieid, m.title, m.original_title, m.release_year
            FROM movies m
            WHERE m.title ILIKE %s OR m.original_title ILIKE %s
            ORDER BY m.release_year DESC, m.title
            LIMIT 20
        """, (f"%{text}%", f"%{text}%")

    def _year_range(self, start, end):
        return """
            SELECT m.movieid, m.title, m.release_year, m.rating, m.vote_count
            FROM movies m
            WHERE m.release_year BETWEEN %s AND %s
            ORDER BY m.release_year, m.title
            LIMIT 30
        """, (start, end)

    def _best_of_year(self, year):
        return """
            SELECT m.movieid, m.title, m.release_year, m.rating, m.vote_count,
                   string_agg(DISTINCT g.name, ', ' ORDER BY g.name) AS genres
            FROM movies m
            LEFT JOIN movie_genres mg ON mg.movieid = m.movieid
            LEFT JOIN genres g ON g.genre_id = mg.genre_id
            WHERE m.release_year = %s AND m.rating IS NOT NULL AND m.vote_count >= 50
            GROUP BY m.movieid, m.title, m.release_year, m.rating, m.vote_count
            ORDER BY m.rating DESC, m.vote_count DESC NULLS LAST, m.title
            LIMIT 10
        """, (year,)

    def _since(self, year):
        return """
            SELECT m.movieid, m.title, m.release_year, m.rating, m.vote_count
            FROM movies m
            WHERE m.release_year >= %s
            ORDER BY m.vote_count DESC NULLS LAST, m.release_year DESC
            LIMIT 20
        """, (year,)

    def answer(self, question: str):
        sql, params = self.parse(question)
        display = self.cur.mogrify(sql, params).decode("utf-8")
        self.cur.execute(sql, params)
        rows = [dict(r) for r in self.cur.fetchall()]
        return display, rows


def print_table(rows, max_rows=20):
    if not rows:
        print("(no rows)")
        return
    cols = list(rows[0].keys())
    data = [[("" if r[c] is None else str(r[c])) for c in cols] for r in rows[:max_rows]]
    widths = [max(len(c), *(len(row[i]) for row in data)) for i, c in enumerate(cols)]
    print(" | ".join(c.ljust(widths[i]) for i, c in enumerate(cols)))
    print("-+-".join("-" * w for w in widths))
    for row in data:
        print(" | ".join(row[i].ljust(widths[i]) for i in range(len(cols))))
    if len(rows) > max_rows:
        print(f"... ({len(rows) - max_rows} more rows)")


EXAMPLES = [
    "The earliest Chinese movie",
    "中国最早的一部电影",
    "In which films directed by Feng Xiaogang has Ge You appeared?",
    "葛优在冯小刚导演的哪些电影里出演过",
    "Chinese comedy movies",
    "中国喜剧电影",
    "science fiction movies since 2010",
    "highest rated movies in 2015",
    "how many movies per country",
    "movies longer than 150 minutes",
    "movies whose title contains love",
    "top genres by number of movies",
    "movies between 2000 and 2010",
    "films directed by Zhang Yimou",
    "movies starring Jackie Chan",
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("question", nargs="?", help="natural-language question")
    parser.add_argument("--demo", action="store_true", help="run all examples")
    parser.add_argument("--interactive", action="store_true")
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    args = parser.parse_args()

    conn = psycopg2.connect(args.dsn)
    conn.autocommit = True
    nlq = NLQ(conn)

    if args.demo:
        RESULTS.mkdir(exist_ok=True)
        output = []
        for q in EXAMPLES:
            print("\n" + "=" * 78)
            print("Q:", q)
            try:
                sql, rows = nlq.answer(q)
                print("SQL:", re.sub(r"\s+", " ", sql).strip())
                print_table(rows)
                output.append({"question": q, "sql": sql, "rows": rows,
                               "row_count": len(rows), "error": None})
            except Exception as exc:  # report unsupported / DB errors in demo
                print("ERROR:", exc)
                output.append({"question": q, "sql": None, "rows": [],
                               "row_count": 0, "error": str(exc)})
        (RESULTS / "nlq_results.json").write_text(
            json.dumps(output, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"\nwrote {RESULTS / 'nlq_results.json'} ({len(output)} questions)")
    elif args.interactive:
        while True:
            try:
                q = input("nlq> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not q:
                continue
            if q in ("quit", "exit", "\\q"):
                break
            try:
                sql, rows = nlq.answer(q)
                print("SQL:", re.sub(r"\s+", " ", sql).strip())
                print_table(rows)
            except Exception as exc:
                print("ERROR:", exc)
    else:
        if not args.question:
            parser.error("provide a question, or use --demo / --interactive")
        sql, rows = nlq.answer(args.question)
        print("SQL:", re.sub(r"\s+", " ", sql).strip())
        print_table(rows)
    conn.close()


if __name__ == "__main__":
    main()
