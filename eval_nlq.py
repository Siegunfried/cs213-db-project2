#!/usr/bin/env python3
"""Measure rule-based NLQ coverage on a held-out paraphrase set."""
import json
from pathlib import Path
import psycopg2
from psycopg2.extras import RealDictCursor
from nlq import NLQ, DEFAULT_DSN

qs = json.loads((Path(__file__).parent / "data" / "nlq_paraphrases.json").read_text(encoding="utf8"))
conn = psycopg2.connect(DEFAULT_DSN); conn.autocommit = True
nlq = NLQ(conn)
rows, ok = [], 0
for q in qs:
    try:
        sql, data = nlq.answer(q)
        ok += 1
        rows.append({"question": q, "answered": True, "row_count": len(data),
                     "sql": " ".join(sql.split())[:300], "error": None})
    except Exception as e:
        rows.append({"question": q, "answered": False, "row_count": 0,
                     "sql": None, "error": str(e)})
out = {"total": len(qs), "answered": ok, "coverage": round(ok / len(qs), 4), "items": rows}
Path("results/nlq_coverage.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf8")
print(json.dumps({"total": len(qs), "answered": ok, "coverage": out["coverage"]}, ensure_ascii=False))
for r in rows:
    print(("OK " if r["answered"] else "ERR"), r["question"], "|", r["row_count"], "|", r["error"] or "")
conn.close()
