#!/usr/bin/env python3
"""Print a compact, report-ready summary of the current result files."""
from __future__ import annotations

import csv
import json
from pathlib import Path

P = Path(__file__).resolve().parent
R = P / "results"
D = P / "data"


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main():
    ml = load(D / "movielens_import_report.json")
    bf = load(D / "tmdb_backfill_report.json")
    old = load(R / "eval_metrics.json")
    new = load(R / "movielens_eval.json")
    print("== data ==")
    print(json.dumps({"movielens": ml, "backfill": bf}, indent=2, ensure_ascii=False))
    if old:
        print("\n== synthetic (old) ==")
        for k, v in old.get("methods", {}).items():
            print(k, "HR", v.get("hit_rate_at_10"), "NDCG", v.get("ndcg_at_10"))
    if new:
        print("\n== MovieLens ==")
        for k, v in new.get("methods", {}).items():
            print(k, "HR", v.get("hit_rate_at_10"), "NDCG", v.get("ndcg_at_10"),
                  "MRR", v.get("mrr_at_10"), "div", v.get("diversity"),
                  "nov", v.get("novelty"), "distinct", v.get("distinct_movies"))
        print("\nsignificance:")
        print(json.dumps(new.get("significance", {}), indent=2, ensure_ascii=False))
    for name in ("tuning.csv", "ablation.csv"):
        path = R / name
        if path.exists():
            print(f"\n== {name} ==")
            with path.open(encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    print(row)


if __name__ == "__main__":
    main()
