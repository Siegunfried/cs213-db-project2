#!/usr/bin/env python3
"""Generate the figures used by report_zh.md / report_final.md.

The script is intentionally data-driven: it reads the current JSON/CSV outputs
and writes PNG files under ``figures/``.  Missing optional files are skipped so
the report can be rebuilt incrementally.

Usage:
    python make_figures.py
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

PROJECT_DIR = Path(__file__).resolve().parent
DATA = PROJECT_DIR / "data"
RESULTS = PROJECT_DIR / "results"
FIG = PROJECT_DIR / "figures"
FIG.mkdir(exist_ok=True)

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun"]
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["figure.dpi"] = 160
plt.rcParams["savefig.bbox"] = "tight"
plt.rcParams["axes.spines.top"] = False
plt.rcParams["axes.spines.right"] = False

BLUE = "#2f6db3"
ORANGE = "#d9772a"
GREEN = "#3a8f5c"
GRAY = "#7a7a7a"
LIGHT = "#eaf0f7"


def box(ax, x, y, w, h, text, fc=LIGHT, ec=BLUE, fs=9):
    p = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.03",
                       linewidth=1.0, edgecolor=ec, facecolor=fc)
    ax.add_patch(p)
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fs,
            color="#1f2937", wrap=True)


def arrow(ax, x1, y1, x2, y2):
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                arrowprops=dict(arrowstyle="->", color="#4b5563", lw=1.2))


def pipeline():
    fig, ax = plt.subplots(figsize=(11.0, 4.0))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    # Three sources on the left, then a single integration/cleaning chain.
    boxes = [
        (0.01, 0.70, 0.20, 0.20, "课程 FilmDB\n9,202 部"),
        (0.01, 0.40, 0.20, 0.20, "TMDb 5000\n2,582 部新片"),
        (0.01, 0.10, 0.20, 0.20, "Wikidata\n208 部华语片"),
        (0.27, 0.33, 0.18, 0.24, "清洗、去重\n元数据回填"),
        (0.50, 0.33, 0.17, 0.24, "PostgreSQL\n3NF schema"),
        (0.72, 0.62, 0.17, 0.20, "相似度\nTop-10"),
        (0.72, 0.18, 0.17, 0.20, "推荐 / NLQ\nSQL"),
    ]
    for b in boxes:
        box(ax, *b)
    for y in (0.80, 0.50, 0.20):
        arrow(ax, 0.21, y, 0.27, 0.45)
    arrow(ax, 0.45, 0.45, 0.50, 0.45)
    arrow(ax, 0.67, 0.47, 0.72, 0.70)
    arrow(ax, 0.67, 0.43, 0.72, 0.30)
    fig.savefig(FIG / "pipeline.png")
    plt.close(fig)


def coverage():
    ml = json.loads((DATA / "movielens_import_report.json").read_text(encoding="utf-8")) \
        if (DATA / "movielens_import_report.json").exists() else {}
    bf = json.loads((DATA / "tmdb_backfill_report.json").read_text(encoding="utf-8")) \
        if (DATA / "tmdb_backfill_report.json").exists() else {}
    old = 9202
    new = 2790
    backfilled = bf.get("matched_filmdb_movies", 0)
    total = old + new
    enriched_before = new
    enriched_after = new + backfilled

    fig, axes = plt.subplots(1, 2, figsize=(10.5, 3.6))
    ax = axes[0]
    labels = ["FilmDB\n旧片", "TMDb\n新片", "Wikidata\n新片"]
    vals = [old, 2582, 208]
    colors = [GRAY, BLUE, ORANGE]
    bars = ax.bar(labels, vals, color=colors, width=0.6)
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v + 150, f"{v:,}", ha="center", fontsize=8)
    ax.set_ylabel("电影数")
    ax.set_title("数据来源", fontsize=10)
    ax.set_ylim(0, max(vals) * 1.18)

    ax = axes[1]
    labels = ["回填前", "回填后"]
    vals = [enriched_before, enriched_after]
    bars = ax.bar(labels, vals, color=[BLUE, GREEN], width=0.5)
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v + 100,
                f"{v:,} 部\n({100 * v / total:.1f}%)", ha="center", fontsize=8)
    ax.set_ylabel("有类型/简介的电影数")
    ax.set_title("元数据覆盖（共 11,992 部）", fontsize=10)
    ax.set_ylim(0, max(vals) * 1.25)
    fig.tight_layout()
    fig.savefig(FIG / "data_coverage.png")
    plt.close(fig)


def method_comparison():
    path = RESULTS / "movielens_eval.json"
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    methods = ["content", "item_cf", "hybrid", "popular"]
    names = {"content": "内容过滤", "item_cf": "Item-CF",
             "hybrid": "混合", "popular": "热门基线"}
    hr = [data["methods"][m]["hit_rate_at_10"] for m in methods]
    nd = [data["methods"][m]["ndcg_at_10"] for m in methods]
    colors = [BLUE, ORANGE, GREEN, GRAY]
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 3.6))
    for ax, vals, title in [(axes[0], hr, "HitRate@10"), (axes[1], nd, "NDCG@10")]:
        bars = ax.bar([names[m] for m in methods], vals, color=colors, width=0.6)
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v + max(vals) * 0.02,
                    f"{v:.4f}", ha="center", fontsize=8)
        ax.set_title(title, fontsize=10)
        ax.set_ylim(0, max(vals) * 1.2 if max(vals) else 0.1)
        ax.tick_params(axis="x", labelsize=8)
    fig.suptitle(f"MovieLens 真实反馈上的方法比较（{data['users']} 个用户）",
                 fontsize=10, y=1.02)
    fig.tight_layout()
    fig.savefig(FIG / "method_comparison.png")
    plt.close(fig)


def tuning():
    path = RESULTS / "tuning.csv"
    if not path.exists():
        return
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    fig, axes = plt.subplots(1, 3, figsize=(11.5, 3.3))
    groups = [
        ("hybrid_alpha", "混合权重 α", axes[0]),
        ("item_cf_neg_w", "负反馈权重 λ", axes[1]),
        ("content_pop_w", "热度权重", axes[2]),
    ]
    for key, title, ax in groups:
        sub = [r for r in rows if r["sweep"] == key]
        if not sub:
            continue
        xs = [float(r["value"]) for r in sub]
        hr = [float(r["hit_rate_at_10"]) for r in sub]
        nd = [float(r["ndcg_at_10"]) for r in sub]
        ax.plot(xs, hr, "o-", color=BLUE, label="HR@10")
        ax.plot(xs, nd, "s--", color=ORANGE, label="NDCG@10")
        ax.set_xlabel(title, fontsize=9)
        ax.set_title(title, fontsize=10)
        ax.tick_params(labelsize=8)
        ax.legend(fontsize=7, frameon=False)
    fig.suptitle("参数敏感性（用户样本）", fontsize=10, y=1.02)
    fig.tight_layout()
    fig.savefig(FIG / "tuning.png")
    plt.close(fig)


def ablation():
    path = RESULTS / "ablation.csv"
    if not path.exists():
        return
    rows = list(csv.DictReader(path.open(encoding="utf-8")))
    names = {
        "full": "完整", "no_negative": "去负反馈", "no_popularity": "去热度",
        "no_recency": "去新近度", "no_actor": "去演员", "no_director": "去导演",
        "no_country": "去国家", "no_year": "去年份",
    }
    labels = [names.get(r["variant"], r["variant"]) for r in rows]
    hr = [float(r["hit_rate_at_10"]) for r in rows]
    nd = [float(r["ndcg_at_10"]) for r in rows]
    fig, ax = plt.subplots(figsize=(10.5, 3.8))
    x = range(len(rows))
    w = 0.38
    ax.bar([i - w / 2 for i in x], hr, w, color=BLUE, label="HR@10")
    ax.bar([i + w / 2 for i in x], nd, w, color=ORANGE, label="NDCG@10")
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels, rotation=20, ha="right", fontsize=8)
    ax.set_title("内容推荐消融实验（用户样本）", fontsize=10)
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "ablation.png")
    plt.close(fig)


def main():
    pipeline()
    coverage()
    method_comparison()
    tuning()
    ablation()
    print("figures written to", FIG)


if __name__ == "__main__":
    main()
