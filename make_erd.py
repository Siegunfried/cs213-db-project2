#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Clean Chen-style core ER diagram for Project 2 (matplotlib)."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon

INK = "#1f2d3d"
BOX_EDGE = "#2f4b6e"
BOX_FILL = "#e8f0f8"
DIA_EDGE = "#7a6a3a"
DIA_FILL = "#f5f0e1"
LINE = "#4a4a4a"

fig, ax = plt.subplots(figsize=(7.8, 4.4))
ax.set_xlim(0, 14); ax.set_ylim(0, 8); ax.axis("off")

def entity(x, y, w, h, title, attrs):
    ax.add_patch(FancyBboxPatch((x, y), w, h,
                                boxstyle="round,pad=0.04,rounding_size=0.08",
                                linewidth=1.1, edgecolor=BOX_EDGE, facecolor=BOX_FILL))
    ax.text(x + w/2, y + h - 0.20, title, ha="center", va="top",
            fontsize=11, fontweight="bold", color=INK)
    for i, a in enumerate(attrs):
        ax.text(x + 0.12, y + h - 0.52 - i*0.22, a, ha="left", va="top",
                fontsize=8.3, color=INK)

def diamond(cx, cy, w, h, label):
    pts = [(cx, cy+h/2), (cx+w/2, cy), (cx, cy-h/2), (cx-w/2, cy)]
    ax.add_patch(Polygon(pts, closed=True, linewidth=1.0,
                         edgecolor=DIA_EDGE, facecolor=DIA_FILL))
    ax.text(cx, cy, label, ha="center", va="center", fontsize=8.0, color=INK)

def line(p1, p2):
    ax.plot([p1[0], p2[0]], [p1[1], p2[1]], color=LINE, linewidth=0.9, zorder=1)

def card(x, y, text):
    ax.text(x, y, text, ha="center", va="center", fontsize=8.0,
            color=LINE, bbox=dict(boxstyle="circle,pad=0.10", fc="white", ec="none"))

# entities
entity(0.4, 4.7, 2.7, 1.5, "COUNTRIES",
       ["PK country_code", "country_name", "continent"])
entity(5.0, 3.1, 3.6, 2.1, "MOVIES",
       ["PK movieid", "title, release_year", "runtime, overview", "source, external_id"])
entity(5.8, 6.4, 2.8, 1.3, "GENRES", ["PK genre_id", "name"])
entity(10.8, 4.7, 2.7, 1.5, "PEOPLE", ["PK peopleid", "name", "tmdb_id"])
entity(0.4, 1.1, 2.7, 1.4, "USERS", ["PK user_id", "username", "FK country_code"])

# relationships
diamond(3.85, 5.45, 1.15, 0.95, "R1")
diamond(7.1, 5.55, 1.15, 0.95, "R2")
diamond(9.55, 5.45, 1.0, 0.95, "R3")
diamond(3.75, 2.05, 1.0, 0.95, "R4")

# lines + cardinalities
line((3.1, 5.45), (3.28, 5.45)); card(3.22, 5.62, "M")
line((4.43, 5.45), (5.0, 4.85)); card(4.65, 5.10, "N")
line((7.1, 6.4), (7.1, 6.03)); card(7.28, 6.22, "M")
line((7.1, 5.08), (7.1, 5.2)); card(7.28, 5.14, "N")
line((10.8, 5.45), (10.05, 5.45)); card(10.55, 5.62, "M")
line((9.05, 5.45), (8.6, 5.2)); card(8.83, 5.10, "N")
line((3.1, 2.05), (3.25, 2.05)); card(3.22, 2.22, "M")
line((4.25, 2.05), (5.35, 3.1)); card(4.65, 2.55, "N")

# legend / note
ax.text(0.4, 0.62, "R1 movie_countries: COUNTRIES M:N MOVIES     R2 movie_genres: GENRES M:N MOVIES",
        fontsize=7.2, color="#555555")
ax.text(0.4, 0.38, "R3 credits: PEOPLE M:N MOVIES                 R4 feedback: USERS M:N MOVIES",
        fontsize=7.2, color="#555555")
ax.text(0.4, 0.14, "Attributes omitted for clarity; ALT_TITLES, forum_* and person_merges are omitted from the core diagram.",
        fontsize=7.2, color="#555555")

plt.tight_layout()
plt.savefig("erd.png", dpi=220, bbox_inches="tight", facecolor="white")
print("wrote erd.png")
