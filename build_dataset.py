#!/usr/bin/env python3
"""Build data/new_movies.csv from public movie datasets.

Sources
-------
* TMDb 5000 Movie Dataset (movies + credits), a public GitHub mirror of the
  Kaggle "TMDB 5000 Movie Dataset":
  https://github.com/carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis
  (raw files are downloaded through a GitHub proxy if unavailable directly)
* Wikidata Query Service (recent Chinese-language films, 2018-2025).

The script de-duplicates against data/filmdb_movies.csv (exported by
load_filmdb.py) using normalised title + release year, keeps only rows with at
least one genre and a non-empty description, and writes one CSV row per movie
with JSON columns for countries, genres, directors and actors.

Usage:
    python build_dataset.py [--raw-dir data/raw] [--refresh]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
FILMDB_INDEX = DATA_DIR / "filmdb_movies.csv"
OUT_CSV = DATA_DIR / "new_movies.csv"

TMDB_MOVIES_URL = ("https://cdn.jsdelivr.net/gh/carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis"
                   "@master/BaseDeDatos/tmdb_5000_movies.csv")
TMDB_CREDITS_URL = ("https://gh-proxy.com/https://raw.githubusercontent.com/carmengcm/"
                    "TMDB_5000_Movie_Dataset_PythonAnalysis/master/BaseDeDatos/tmdb_5000_credits.csv")
WIKIDATA_QUERY = """SELECT ?film ?filmLabel ?zhLabel ?date ?country ?desc
(GROUP_CONCAT(DISTINCT ?genreLabel; separator="|") AS ?genres)
(GROUP_CONCAT(DISTINCT ?directorLabel; separator="|") AS ?directors)
(GROUP_CONCAT(DISTINCT ?actorLabel; separator="|") AS ?actors)
WHERE {
  VALUES ?country { wd:Q148 wd:Q8646 wd:Q865 }
  VALUES ?lang { wd:Q7850 wd:Q9192 wd:Q7033959 }
  ?film wdt:P31 wd:Q11424; wdt:P495 ?country; wdt:P364 ?lang; wdt:P577 ?date.
  FILTER(YEAR(?date) >= 2018 && YEAR(?date) <= 2025)
  OPTIONAL { ?film wdt:P136 ?genre. ?genre rdfs:label ?genreLabel. FILTER(LANG(?genreLabel)="en") }
  OPTIONAL { ?film wdt:P57 ?director. ?director rdfs:label ?directorLabel. FILTER(LANG(?directorLabel)="en") }
  OPTIONAL { ?film wdt:P161 ?actor. ?actor rdfs:label ?actorLabel. FILTER(LANG(?actorLabel)="en") }
  OPTIONAL { ?film rdfs:label ?zhLabel. FILTER(LANG(?zhLabel)="zh") }
  OPTIONAL { ?film schema:description ?desc. FILTER(LANG(?desc)="en") }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,zh". }
}
GROUP BY ?film ?filmLabel ?zhLabel ?date ?country ?desc
LIMIT 1200"""

QID_TO_COUNTRY = {"Q148": ("cn", "China"), "Q8646": ("hk", "Hong Kong"), "Q865": ("tw", "Taiwan")}
GENRE_SYNONYMS = {
    "science fiction": "Science Fiction", "sci-fi": "Science Fiction",
    "tv movie": "TV Movie", "film-noir": "Film-Noir", "film noir": "Film-Noir",
    "historical": "History", "history": "History", "biographical": "Biography",
    "biopic": "Biography", "musical": "Music", "animated": "Animation",
    "animation": "Animation", "documentary": "Documentary",
}
CONTINENT_BY_CODE = {
    "cn": "ASIA", "hk": "ASIA", "tw": "ASIA", "jp": "ASIA", "kr": "ASIA", "in": "ASIA",
    "sg": "ASIA", "th": "ASIA", "my": "ASIA", "id": "ASIA", "ph": "ASIA", "vn": "ASIA",
    "us": "AMERICA", "ca": "AMERICA", "mx": "AMERICA", "br": "AMERICA", "ar": "AMERICA",
    "cl": "AMERICA", "co": "AMERICA", "pe": "AMERICA", "ve": "AMERICA", "uy": "AMERICA",
    "gb": "EUROPE", "fr": "EUROPE", "de": "EUROPE", "it": "EUROPE", "es": "EUROPE",
    "ru": "EUROPE", "se": "EUROPE", "no": "EUROPE", "dk": "EUROPE", "fi": "EUROPE",
    "nl": "EUROPE", "be": "EUROPE", "ch": "EUROPE", "at": "EUROPE", "pl": "EUROPE",
    "cz": "EUROPE", "hu": "EUROPE", "ie": "EUROPE", "pt": "EUROPE", "gr": "EUROPE",
    "tr": "ASIA", "il": "ASIA", "ae": "ASIA", "ir": "ASIA", "au": "OCEANIA",
    "nz": "OCEANIA", "za": "AFRICA", "eg": "AFRICA", "ng": "AFRICA", "ma": "AFRICA",
}


def norm_title(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[^0-9a-z㐀-鿿]+", "", text)


def download(url: str, dest: Path):
    if dest.exists() and dest.stat().st_size > 0:
        return
    print(f"downloading {url} -> {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as src, dest.open("wb") as out:
        while True:
            chunk = src.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)


def load_tmdb(raw: Path, refresh: bool):
    movies_path, credits_path = raw / "tmdb_5000_movies.csv", raw / "tmdb_5000_credits.csv"
    if refresh or not movies_path.exists():
        download(TMDB_MOVIES_URL, movies_path)
    if refresh or not credits_path.exists():
        download(TMDB_CREDITS_URL, credits_path)
    credits = {}
    with credits_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            credits[row["movie_id"]] = row
    out = []
    with movies_path.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            out.append((row, credits.get(row["id"], {})))
    return out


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


def load_filmdb_keys():
    keys = set()
    if not FILMDB_INDEX.exists():
        return keys
    with FILMDB_INDEX.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            keys.add((norm_title(row["title"]), int(row["release_year"])))
    return keys


def build(refresh: bool):
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    filmdb_keys = load_filmdb_keys()
    if not filmdb_keys:
        raise SystemExit("data/filmdb_movies.csv missing; run load_filmdb.py first")

    rows = []
    seen = set(filmdb_keys)
    extra_countries = {}
    stats = {"tmdb_raw": 0, "tmdb_kept": 0, "tmdb_duplicate": 0,
             "tmdb_missing_fields": 0, "wikidata_raw": 0, "wikidata_kept": 0,
             "wikidata_duplicate": 0, "wikidata_old": 0,
             "feng_raw": 0, "feng_kept": 0, "feng_skipped": 0}

    for row, cred in load_tmdb(RAW_DIR, refresh):
        stats["tmdb_raw"] += 1
        genres = [canonical_genre(g.get("name", "")) for g in parse_json(row.get("genres"), [])]
        genres = sorted({g for g in genres if g})
        overview = (row.get("overview") or "").strip()
        release = (row.get("release_date") or "").strip()
        if not genres or not overview or len(release) < 4 or not release[:4].isdigit():
            stats["tmdb_missing_fields"] += 1
            continue
        year = int(release[:4])
        if not (1888 <= year <= 2026):
            stats["tmdb_missing_fields"] += 1
            continue
        title = (row.get("title") or "").strip()
        original = (row.get("original_title") or "").strip() or None
        key = (norm_title(title), year)
        key_orig = (norm_title(original), year) if original else key
        if key in seen or key_orig in seen:
            stats["tmdb_duplicate"] += 1
            continue

        cast = parse_json(cred.get("cast"), [])
        crew = parse_json(cred.get("crew"), [])
        actors = []
        for c in sorted(cast, key=lambda x: x.get("order", 10**6))[:8]:
            name = (c.get("name") or "").strip()
            if name:
                actors.append({"id": c.get("id"), "name": name,
                               "character": (c.get("character") or "")[:300] or None,
                               "order": c.get("order")})
        directors = []
        for c in crew:
            if c.get("job") == "Director" and (c.get("name") or "").strip():
                directors.append({"id": c.get("id"), "name": c["name"].strip()})
        directors = list({d["id"]: d for d in directors}.values())[:3]

        countries = []
        for c in parse_json(row.get("production_countries"), []):
            code = (c.get("iso_3166_1") or "").lower()
            if len(code) == 2 and code.isalpha() and code not in [x["code"] for x in countries]:
                countries.append({"code": code, "name": c.get("name") or code.upper()})
                if code not in CONTINENT_BY_CODE:
                    extra_countries.setdefault(code, c.get("name") or code.upper())
        if not countries:
            stats["tmdb_missing_fields"] += 1
            continue

        rating = float(row["vote_average"]) if row.get("vote_average") not in (None, "") else None
        vote_count = int(float(row["vote_count"])) if row.get("vote_count") not in (None, "") else None
        popularity = float(row["popularity"]) if row.get("popularity") not in (None, "") else None
        runtime = int(float(row["runtime"])) if row.get("runtime") not in (None, "", "0") else None

        rows.append({
            "source": "tmdb", "external_id": str(row["id"]), "title": title,
            "original_title": original, "release_year": year, "runtime": runtime,
            "overview": overview, "rating": rating, "vote_count": vote_count,
            "popularity": popularity, "countries": countries, "genres": genres,
            "directors": directors, "actors": actors,
            "alt_titles": [t for t in {original} if t and t != title],
        })
        seen.add(key)
        seen.add(key_orig)
        stats["tmdb_kept"] += 1

    # ---- Wikidata recent Chinese-language films -------------------------
    wd_path = RAW_DIR / "wikidata_recent_chinese.json"
    if refresh or not wd_path.exists():
        import requests
        resp = requests.get("https://query.wikidata.org/sparql",
                            params={"query": WIKIDATA_QUERY, "format": "json"},
                            timeout=180,
                            headers={"User-Agent": "CS213Project/1.0 (educational)"})
        resp.raise_for_status()
        wd_path.write_bytes(resp.content)
    wd = json.loads(wd_path.read_text(encoding="utf-8"))["results"]["bindings"]
    grouped = {}
    for item in wd:
        qid = item["film"]["value"].rsplit("/", 1)[-1]
        entry = grouped.setdefault(qid, {
            "title": item.get("filmLabel", {}).get("value"),
            "zh": item.get("zhLabel", {}).get("value"),
            "desc": item.get("desc", {}).get("value"),
            "genres": set(), "directors": set(), "actors": set(),
            "countries": set(), "years": set(),
        })
        entry["years"].add(int(item["date"]["value"][:4]))
        cname = item.get("country", {}).get("value", "").rsplit("/", 1)[-1]
        if cname in QID_TO_COUNTRY:
            entry["countries"].add(QID_TO_COUNTRY[cname][0])
        if item.get("genres"):
            entry["genres"].update(item["genres"]["value"].split("|"))
        if item.get("directors"):
            entry["directors"].update(item["directors"]["value"].split("|"))
        if item.get("actors"):
            entry["actors"].update(item["actors"]["value"].split("|"))

    for qid, e in grouped.items():
        stats["wikidata_raw"] += 1
        title = (e["title"] or e["zh"] or "").strip()
        desc = (e["desc"] or "").strip()
        genres = sorted({canonical_genre(g) for g in e["genres"] if g.strip()})
        m = re.match(r"^(19|20)\d{2}\b", desc)
        year = int(m.group(0)) if m else min(e["years"])
        if year < 2018:
            stats["wikidata_old"] += 1
            continue
        if not title or not desc or not genres:
            stats["wikidata_old"] += 1
            continue
        key = (norm_title(title), year)
        if key in seen or (e["zh"] and (norm_title(e["zh"]), year) in seen):
            stats["wikidata_duplicate"] += 1
            continue
        countries = [{"code": c, "name": dict((v[0], v[1]) for v in QID_TO_COUNTRY.values())[c]}
                     for c in sorted(e["countries"]) if c]
        if not countries:
            countries = [{"code": "cn", "name": "China"}]
        rows.append({
            "source": "wikidata", "external_id": qid, "title": title,
            "original_title": e["zh"], "release_year": year, "runtime": None,
            "overview": desc, "rating": None, "vote_count": None, "popularity": None,
            "countries": countries, "genres": genres,
            "directors": [{"id": None, "name": n.strip()} for n in sorted(e["directors"]) if n.strip()][:3],
            "actors": [{"id": None, "name": n.strip(), "character": None, "order": None}
                       for n in sorted(e["actors"]) if n.strip()][:10],
            "alt_titles": [e["zh"]] if e["zh"] and e["zh"] != title else [],
        })
        seen.add(key)
        stats["wikidata_kept"] += 1


    # ---- Selected director filmography (Feng Xiaogang) -------------------
    # Needed so that questions such as "In which films directed by Feng
    # Xiaogang has Ge You appeared?" are answerable.  Real Wikidata data.
    feng_path = RAW_DIR / "wikidata_feng_xiaogang.json"
    if feng_path.exists():
        feng = json.loads(feng_path.read_text(encoding="utf-8"))["results"]["bindings"]
        feng_group = {}
        for item in feng:
            qid = item["film"]["value"].rsplit("/", 1)[-1]
            e = feng_group.setdefault(qid, {
                "title": item.get("filmLabel", {}).get("value"),
                "zh": item.get("zhLabel", {}).get("value"),
                "desc": item.get("desc", {}).get("value"),
                "genres": set(), "actors": set(), "countries": set(), "years": set(),
            })
            e["years"].add(int(item["date"]["value"][:4]))
            if item.get("genres"):
                e["genres"].update(item["genres"]["value"].split("|"))
            if item.get("actors"):
                e["actors"].update(item["actors"]["value"].split("|"))
            if item.get("countries"):
                e["countries"].update(item["countries"]["value"].split("|"))
        label_to_code = {
            "china": "cn", "hong kong": "hk", "taiwan": "tw",
            "united states of america": "us", "united states": "us",
            "japan": "jp", "south korea": "kr", "france": "fr",
            "united kingdom": "gb", "canada": "ca", "australia": "au",
        }
        name_to_code = {"cn": "China", "hk": "Hong Kong", "tw": "Taiwan",
                        "us": "United States", "jp": "Japan", "kr": "South Korea",
                        "fr": "France", "gb": "United Kingdom", "ca": "Canada",
                        "au": "Australia"}
        seen_qids = {r["external_id"] for r in rows if r["source"] == "wikidata"}
        stats["feng_raw"] = len(feng_group)
        stats["feng_kept"] = 0
        stats["feng_skipped"] = 0
        for qid, e in feng_group.items():
            title = (e["title"] or e["zh"] or "").strip()
            desc = (e["desc"] or "").strip()
            genres = sorted({canonical_genre(g) for g in e["genres"] if g.strip()})
            m = re.match(r"^(19|20)\d{2}", desc)
            year = int(m.group(0)) if m else min(e["years"])
            if not title or not desc or not genres or not (1990 <= year <= 2026):
                stats["feng_skipped"] += 1
                continue
            key = (norm_title(title), year)
            if qid in seen_qids or key in seen:
                stats["feng_skipped"] += 1
                continue
            codes = []
            for label in e["countries"]:
                code = label_to_code.get(label.strip().lower())
                if code and code not in codes:
                    codes.append(code)
            if not codes:
                codes = ["cn"]
            rows.append({
                "source": "wikidata", "external_id": qid, "title": title,
                "original_title": e["zh"], "release_year": year, "runtime": None,
                "overview": desc, "rating": None, "vote_count": None, "popularity": None,
                "countries": [{"code": c, "name": name_to_code[c]} for c in codes],
                "genres": genres,
                "directors": [{"id": None, "name": "Feng Xiaogang"}],
                "actors": [{"id": None, "name": n.strip(), "character": None, "order": None}
                           for n in sorted(e["actors"]) if n.strip()][:12],
                "alt_titles": [e["zh"]] if e["zh"] and e["zh"] != title else [],
            })
            seen.add(key)
            seen_qids.add(qid)
            stats["feng_kept"] += 1

    rows.sort(key=lambda r: (r["source"], int(r["release_year"]), r["external_id"].zfill(12)))

    DATA_DIR.mkdir(exist_ok=True)
    fieldnames = ["source", "external_id", "title", "original_title", "release_year",
                  "runtime", "overview", "rating", "vote_count", "popularity",
                  "countries", "genres", "directors", "actors", "alt_titles"]
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            out = dict(r)
            for col in ("countries", "genres", "directors", "actors", "alt_titles"):
                out[col] = json.dumps(r[col], ensure_ascii=False, separators=(",", ":"))
            writer.writerow(out)

    summary = {
        "stats": stats,
        "kept_total": len(rows),
        "kept_tmdb": stats["tmdb_kept"],
        "kept_wikidata": sum(1 for r in rows if r["source"] == "wikidata"),
        "chinese_recent_rows": sum(
            1 for r in rows if any(c["code"] in ("cn", "hk", "tw") for c in r["countries"])
            and r["release_year"] >= 2018),
        "rows_with_genres": sum(1 for r in rows if r["genres"]),
        "rows_with_overview": sum(1 for r in rows if (r["overview"] or "").strip()),
        "synthetic_rows": 0,
        "extra_countries": extra_countries,
        "sources": {
            "tmdb5000": {
                "url": "https://github.com/carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis",
                "license_note": "Public GitHub mirror of the Kaggle TMDb 5000 dataset; metadata from TMDb."
            },
            "wikidata": {
                "url": "https://query.wikidata.org/",
                "query_years": "2018-2025",
                "license": "CC0"
            },
        },
    }
    (DATA_DIR / "source_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="re-download raw datasets")
    args = parser.parse_args()
    build(args.refresh)
