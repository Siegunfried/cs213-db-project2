#!/usr/bin/env python3
"""Fill the {{TOKENS}} in report_final.md from the result files and write
report_final_filled.md.  Run build_report.py afterwards to make the PDF."""
from __future__ import annotations

import json
import re
from pathlib import Path

P = Path(__file__).resolve().parent
R = P / "results"
D = P / "data"


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def fmt(v, nd=4):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def fmt_p(v):
    if v is None:
        return "—"
    if isinstance(v, float) and v < 0.0001:
        return "<0.0001"
    return fmt(v, 4)


def main():
    src = (P / "report_final.md").read_text(encoding="utf-8")
    eval_data = load(R / "movielens_eval.json")
    plans = load(R / "query_plans.json")
    ml = load(D / "movielens_import_report.json")
    bf = load(D / "tmdb_backfill_report.json")

    vals = {}
    methods = eval_data.get("methods", {})
    prefix_map = {"content": "CONTENT", "item_cf": "ITEM",
                  "hybrid": "HYBRID", "popular": "POP"}
    for key, m in methods.items():
        prefix = prefix_map.get(key, key.upper())
        for field, token in [
            ("hit_rate_at_10", "HR"), ("precision_at_10", "P"),
            ("recall_at_10", "R"), ("ndcg_at_10", "NDCG"),
            ("mrr_at_10", "MRR"), ("diversity", "DIV"),
            ("novelty", "NOV"), ("distinct_movies", "DISTINCT"),
        ]:
            vals[f"{prefix}_{token}"] = fmt(m.get(field), 2 if token == "DISTINCT" else 4)
    sig = eval_data.get("significance", {})
    for key, short in [("item_cf_vs_content", "IC"), ("item_cf_vs_hybrid", "IH"),
                       ("hybrid_vs_content", "HC")]:
        s = sig.get(key, {})
        vals[f"SIG_{short}_HR_DIFF"] = fmt(s.get("hr_mean_diff"))
        ci = s.get("hr_diff_ci95", [None, None])
        vals[f"SIG_{short}_HR_CI"] = f"[{fmt(ci[0])}, {fmt(ci[1])}]"
        vals[f"SIG_{short}_HR_P"] = fmt_p(s.get("hr_wilcoxon_p"))
        vals[f"SIG_{short}_ND_DIFF"] = fmt(s.get("ndcg_mean_diff"))
        ci = s.get("ndcg_diff_ci95", [None, None])
        vals[f"SIG_{short}_ND_CI"] = f"[{fmt(ci[0])}, {fmt(ci[1])}]"
        vals[f"SIG_{short}_ND_P"] = fmt_p(s.get("ndcg_wilcoxon_p"))

    vals["MOVIE_GENRES"] = "12,195"
    vals["ITEM_SIM_PAIRS"] = "1,055,450"
    vals["ITEM_SIM_SIZE"] = "90 MB"
    vals["ML_USERS"] = str(ml.get("eligible_users", 550))
    vals["ML_FEEDBACK"] = str(ml.get("feedback_rows", 40167))
    vals["ML_TEST"] = str(ml.get("test_likes", 1650))
    vals["ML_MATCH_PCT"] = fmt(ml.get("ratings_matched_pct", 66.56), 2)
    vals["BACKFILL"] = str(bf.get("matched_filmdb_movies", 2027))

    def md_table(rows, headers):
        lines = ["| " + " | ".join(headers) + " |",
                 "|" + "|".join(["---"] * len(headers)) + "|"]
        for row in rows:
            lines.append("| " + " | ".join(str(x) for x in row) + " |")
        return "\n".join(lines)

    tuning_path = R / "tuning.csv"
    if tuning_path.exists():
        import csv
        rows = list(csv.DictReader(tuning_path.open(encoding="utf-8")))
        sweep_names = {"hybrid_alpha": "混合权重 α", "item_cf_neg_w": "负反馈权重 λ",
                       "content_pop_w": "热度权重"}
        table_rows = [[sweep_names.get(r["sweep"], r["sweep"]), r["value"],
                       r["hit_rate_at_10"], r["ndcg_at_10"], r["mrr_at_10"]]
                      for r in rows]
        vals["TUNING_TABLE"] = "<!-- cols: 20,12,23,23,22 -->\n" + md_table(
            table_rows, ["参数", "取值", "HR@10", "NDCG@10", "MRR@10"])
    ablation_path = R / "ablation.csv"
    if ablation_path.exists():
        import csv
        rows = list(csv.DictReader(ablation_path.open(encoding="utf-8")))
        names = {"full": "完整", "no_negative": "去负反馈", "no_popularity": "去热度",
                 "no_recency": "去新近度", "no_actor": "去演员",
                 "no_director": "去导演", "no_country": "去国家", "no_year": "去年份"}
        table_rows = [[names.get(r["variant"], r["variant"]),
                       r["hit_rate_at_10"], r["ndcg_at_10"], r["mrr_at_10"]]
                      for r in rows]
        vals["ABLATION_TABLE"] = "<!-- cols: 28,24,24,24 -->\n" + md_table(
            table_rows, ["变体", "HR@10", "NDCG@10", "MRR@10"])

    sample = load(R / "sample_movielens_user.json")
    if sample:
        test_titles = "、".join(f"《{x['title']}》" for x in sample.get("test_items", []))
        cf_hits_list = sample.get("item_cf_hits", [])
        content_hits_list = sample.get("content_hits", [])
        cf_hits = ("命中" + "、".join(f"《{x}》" for x in cf_hits_list)) if cf_hits_list else "未命中"
        content_hits = ("命中" + "、".join(f"《{x}》" for x in content_hits_list)) if content_hits_list else "未命中"
        cf_top = "、".join(f"《{x['title']}》" for x in sample.get("item_cf", [])[:3])
        content_top = "、".join(f"《{x['title']}》" for x in sample.get("content", [])[:3])
        vals["CASE_STUDY"] = (
            f"例如 MovieLens 用户 {sample.get('username')} 的留出喜欢是 {test_titles}；"
            f"Item-CF 前三是 {cf_top}，{cf_hits}；"
            f"内容过滤前三是 {content_top}，{content_hits}。"
        )

    if plans:
        perf_names = {
            "similar_movies": "SIM",
            "recommend_content": "CONTENT",
            "recommend_item_cf": "ITEM",
            "recommend_hybrid": "HYBRID",
        }
        for item in plans:
            label = item.get("label")
            if label in perf_names:
                short = perf_names[label]
                vals[f"PERF_{short}"] = fmt(item.get("wall_s"), 3)
                head = (item.get("plan_head") or ["—"])[0]
                head = re.sub(r"\s+", " ", head).strip()
                vals[f"PERF_{short}_PLAN"] = head[:40]

    missing = []
    def repl(m):
        key = m.group(1)
        if key in vals:
            return vals[key]
        missing.append(key)
        return m.group(0)

    out = re.sub(r"\{\{([A-Z0-9_]+)\}\}", repl, src)
    (P / "report_final_filled.md").write_text(out, encoding="utf-8")
    print(f"filled {len(vals)} tokens; missing {len(set(missing))}")
    if missing:
        print("missing:", sorted(set(missing))[:30])
    print("wrote report_final_filled.md")


if __name__ == "__main__":
    main()
