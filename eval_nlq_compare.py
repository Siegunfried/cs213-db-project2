#!/usr/bin/env python3
"""Compare regex/template NLQ and slot-filling NLQ on a paraphrase set."""
import json
from pathlib import Path
import psycopg2
from nlq import NLQ, DEFAULT_DSN
from nlq_slots import SlotNLQ

qs = json.loads((Path(__file__).parent / "data" / "nlq_paraphrases.json").read_text(encoding="utf8"))
conn = psycopg2.connect(DEFAULT_DSN); conn.autocommit = True
engines = {"rule": NLQ(conn), "slots": SlotNLQ(conn)}
result = {"total": len(qs), "engines": {}}
for name, engine in engines.items():
    items, answered, nonempty = [], 0, 0
    for q in qs:
        try:
            sql, rows = engine.answer(q)
            answered += 1
            if rows:
                nonempty += 1
            items.append({"question": q, "answered": True, "row_count": len(rows),
                          "sql": " ".join(sql.split())[:300], "error": None})
        except Exception as e:
            items.append({"question": q, "answered": False, "row_count": 0,
                          "sql": None, "error": str(e)})
    result["engines"][name] = {
        "answered": answered,
        "nonempty": nonempty,
        "coverage": round(answered / len(qs), 4),
        "effective_coverage": round(nonempty / len(qs), 4),
        "items": items,
    }
Path("results/nlq_compare.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
for name, r in result["engines"].items():
    print(f"{name}: answered {r['answered']}/{result['total']} ({r['coverage']:.2f}), "
          f"nonempty {r['nonempty']}/{result['total']} ({r['effective_coverage']:.2f})")
    for it in r["items"]:
        if not it["answered"]:
            print("  ERR", it["question"], "|", it["error"])
conn.close()
