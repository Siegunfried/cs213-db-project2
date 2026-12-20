#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_report.py — 中文 Markdown -> 学术风格 HTML -> PDF（Edge headless）。

用法：
    python build_report.py INPUT.md OUTPUT.pdf

流程：
  1. 读取 Markdown，提取 $$...$$ / $...$ 并用 matplotlib mathtext 渲染为 300dpi PNG；
  2. 用 python-markdown 转换为 HTML（tables / fenced_code / attr_list / md_in_html / sane_lists）；
  3. BeautifulSoup 后处理：表格列宽、表题上图下、图片题注、摘要细线块、标题块、参考文献悬挂缩进；
  4. 用 Microsoft Edge --headless=new --print-to-pdf 打印 A4 PDF；
  5. 用 PyMuPDF 从第 2 页起加页眉（短标题 + 日期 + 细线），每页加页脚“第 N 页”，写元数据。

作者可在 Markdown 中使用：
  <!-- cols: 18,50,16,16 -->   紧邻表格之前，指定列宽百分比（可不等 100，会自动归一化）
  <!-- pagebreak -->            强制分页
  ![图 1 说明](erd.png)         图片；alt 文本作为图题
  $$...$$                      独立公式；末尾 (1) 会作为公式编号右对齐
  $...$                        行内公式（含中文也可，自动用 SimSun 渲染中文）
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html as html_lib
import io
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

try:
    import markdown
    from bs4 import BeautifulSoup, NavigableString, Tag
except ImportError as exc:  # pragma: no cover
    sys.exit(f"缺少依赖：{exc}. 请先 pip install markdown beautifulsoup4")

import matplotlib

matplotlib.use("Agg")
from matplotlib import rcParams
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from PIL import Image

try:
    import fitz  # PyMuPDF
except ImportError as exc:  # pragma: no cover
    sys.exit(f"缺少 PyMuPDF：{exc}. 请先 pip install PyMuPDF")

# matplotlib 在找不到 STIX 时会打印大量 findfont 警告，这里静音。
logging.getLogger("matplotlib").setLevel(logging.ERROR)
logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0
A4_W_MM = 210.0
MARGIN_MM = 22.0
CONTENT_W_MM = A4_W_MM - 2 * MARGIN_MM          # 166 mm
MARGIN_PT = MARGIN_MM / MM_PER_INCH * PT_PER_INCH  # 62.36 pt

DPI = 300
MATH_FONT_SIZE = 10.5
# 公式可用宽度：正文宽减去右侧编号列（约 12mm）
EQ_MAX_PX = int((CONTENT_W_MM - 12.0) / MM_PER_INCH * DPI)

FORBIDDEN_LINE_START = "，。；：、）》】」』！？％…·"

# 行内/独立公式占位符：只含大写字母和数字，避免被 markdown 改写。
DISPLAY_TOKEN = "ZQDISPLAYMATH{:04d}ZQ"
INLINE_TOKEN = "ZQINLINEMATH{:04d}ZQ"

CJK_RUN_RE = re.compile(
    r"([\u2e80-\u2fff\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff"
    r"\uf900-\ufaff\uff00-\uffef]+)"
)

# 表格中不应被拆开的片段：
#   （0.6632） / (0.6632) / [0.0833, 0.4167] / FilmDB / NDCG@10 ...
NOWRAP_RE = re.compile(
    r"(（[\d.,\s%]+）|\([\d.,\s%]+\)|\[[\d.,\s%]+\]"
    r"|[A-Za-z@][A-Za-z0-9@'’_.\-]*)"
)

NUMERIC_CELL_RE = re.compile(r"^[\s\d.,%+\-–—±/()\[\]]+$")

FALLBACK_CSS = """
@page { size: A4 portrait; margin: 22mm; }
body { margin:0; font-family:"Times New Roman","SimSun",serif; font-size:10.5pt; line-height:1.7;
       text-align:justify; text-justify:inter-ideograph; line-break:strict;
       word-break:normal; overflow-wrap:break-word; }
h1,h2,h3,h4 { font-family:"Times New Roman","SimHei",sans-serif; break-after:avoid; }
p { margin:0 0 .38em 0; text-indent:2em; }
table { width:100%; border-collapse:collapse; table-layout:fixed; font-size:8.7pt;
        border-top:1.2pt solid #000; border-bottom:1.2pt solid #000; }
th { border-bottom:.65pt solid #000; font-family:"Times New Roman","SimHei",sans-serif; }
td,th { padding:3pt; }
.equation { display:grid; grid-template-columns:1fr 3.2em; align-items:center; }
.equation img { max-width:100%; height:auto; }
.equation .eqno { text-align:right; }
figure.figure { text-align:center; break-inside:avoid; }
figure.figure img { max-width:100%; height:auto; }
figcaption { font-family:"Times New Roman","SimHei",sans-serif; font-size:9pt; margin-top:4pt; }
.pagebreak { break-after:page; page-break-after:always; height:0; }
""".strip()


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def die(msg: str) -> "NoReturn":
    print(f"错误：{msg}", file=sys.stderr)
    raise SystemExit(1)


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return path.read_text(encoding="gb18030")


def write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def esc(text: str) -> str:
    return html_lib.escape(text, quote=True)


def cjk_width(text: str) -> int:
    """粗略显示宽度：全角/宽字符算 2，其余算 1。"""
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1
    return width


def short_hash(text: str, n: int = 12) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:n]


def px_to_mm(px: float) -> float:
    return px / DPI * MM_PER_INCH


def looks_like_table_separator(line: str) -> bool:
    s = line.strip()
    if "-" not in s or "|" not in s:
        return False
    return bool(re.fullmatch(r"\|?[\s:|\-]+\|?[\s:|\-]*", s))


def parse_cols_marker(line: str):
    m = re.search(r"<!--\s*cols\s*:\s*([^>]+?)\s*-->", line, re.I)
    if not m:
        return None
    values = []
    for part in m.group(1).split(","):
        p = part.strip().rstrip("%")
        if not p:
            continue
        try:
            v = float(p)
        except ValueError:
            return None
        if v <= 0:
            return None
        values.append(v)
    return values or None


def normalize_widths(values):
    values = [max(0.1, float(v)) for v in values]
    total = sum(values)
    return [v / total * 100.0 for v in values]


# ---------------------------------------------------------------------------
# 公式渲染
# ---------------------------------------------------------------------------

class MathRenderer:
    """用 matplotlib mathtext 渲染公式；中文片段走 SimSun。"""

    def __init__(self, outdir: Path, fontsize: float = MATH_FONT_SIZE, dpi: int = DPI):
        self.outdir = Path(outdir)
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.fontsize = fontsize
        self.dpi = dpi
        self._cache: dict[str, tuple[bytes, int, int]] = {}

        rcParams.update({
            "mathtext.fontset": "custom",
            # 拉丁字母/数学符号用 Times，接近论文正文
            "mathtext.rm": "Times New Roman",
            "mathtext.it": "Times New Roman:italic",
            "mathtext.bf": "Times New Roman:bold",
            # \mathsf 借给中文使用；SimSun 覆盖全部中文字形
            "mathtext.sf": "SimSun",
            "mathtext.tt": "Consolas",
            "mathtext.default": "it",
            "axes.unicode_minus": False,
        })

    # ---- TeX 预处理 --------------------------------------------------

    @staticmethod
    def _prepare(tex: str) -> str:
        tex = tex.strip()

        # 1) 中文（含全角标点）包进 \mathsf{...}，由 SimSun 渲染。
        tex = CJK_RUN_RE.sub(lambda m: r"\mathsf{" + m.group(1) + "}", tex)

        # 2) 标识符里的下划线转义；真正的下标 _{...} 保留。
        tex = re.sub(r"(?<=[A-Za-z0-9])_(?=[A-Za-z0-9])", r"\_", tex)

        # 3) 常见函数名排成正体（mathtext 支持 \max \min \ln \log）。
        funcs = {
            "max": r"\max",
            "min": r"\min",
            "ln": r"\ln",
            "log": r"\log",
            "sim": r"\mathrm{sim}",
            "mean": r"\mathrm{mean}",
        }

        def repl(m):
            return funcs.get(m.group(1), m.group(0))

        tex = re.sub(
            r"(?<![\\A-Za-z])(max|min|ln|log|sim|mean)(?![A-Za-z])",
            repl,
            tex,
        )
        return tex

    # ---- 渲染 --------------------------------------------------------

    def _render_bytes(self, tex: str) -> tuple[bytes, int, int]:
        key = short_hash(tex + f"|{self.fontsize}|{self.dpi}", 20)
        if key in self._cache:
            return self._cache[key]

        fig = Figure(figsize=(0.01, 0.01), dpi=self.dpi)
        FigureCanvasAgg(fig)
        fig.patch.set_alpha(0.0)
        fig.text(0, 0, f"${tex}$", fontsize=self.fontsize, color="black",
                 ha="left", va="baseline")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=self.dpi, bbox_inches="tight",
                    pad_inches=0.012, transparent=True)
        data = buf.getvalue()
        im = Image.open(io.BytesIO(data))
        w, h = im.size
        self._cache[key] = (data, w, h)
        return data, w, h

    def _write(self, data: bytes, name: str) -> None:
        path = self.outdir / name
        if not path.exists():
            path.write_bytes(data)

    def _fallback_html(self, tex: str) -> str:
        return f'<span class="math-text">{esc(tex)}</span>'

    # ---- 行内公式 ----------------------------------------------------

    def render_inline(self, tex: str):
        prepared = self._prepare(tex)
        try:
            data, w, h = self._render_bytes(prepared)
        except Exception as exc:  # mathtext 解析失败时退回斜体文本
            print(f"  [warn] 行内公式渲染失败：{tex!r} ({exc})", file=sys.stderr)
            return {"html": self._fallback_html(tex), "w": 0, "h": 0}
        name = f"math_{short_hash(prepared)}.png"
        self._write(data, name)
        width_mm = px_to_mm(w)
        # 行内公式按原始 10.5pt 的物理宽度显示
        style = f'width:{width_mm:.2f}mm;height:{px_to_mm(h):.2f}mm'
        html_str = (
            f'<img class="imath" src="{name}" style="{style}" '
            f'alt="{esc(tex)}" />'
        )
        return {"html": html_str, "w": w, "h": h, "name": name}

    # ---- 独立公式 ----------------------------------------------------

    @staticmethod
    def _split_terms(tex: str) -> tuple[list[str], list[str]]:
        """在顶层二元 + / - 处切分；跳过括号、花括号和 |...| 内部。"""
        terms: list[str] = []
        ops: list[str] = []
        buf: list[str] = []
        brace = paren = bracket = 0
        in_abs = False
        i = 0
        while i < len(tex):
            ch = tex[i]
            if ch == "\\":
                buf.append(tex[i:i + 2])
                i += 2
                continue
            if ch == "{":
                brace += 1
            elif ch == "}":
                brace = max(0, brace - 1)
            elif ch == "(":
                paren += 1
            elif ch == ")":
                paren = max(0, paren - 1)
            elif ch == "[":
                bracket += 1
            elif ch == "]":
                bracket = max(0, bracket - 1)
            elif ch == "|":
                in_abs = not in_abs

            if (ch in "+-" and brace == 0 and paren == 0 and bracket == 0
                    and not in_abs):
                prev = tex[i - 1] if i > 0 else ""
                nxt = tex[i + 1] if i + 1 < len(tex) else ""
                if prev.isspace() and nxt.isspace():
                    terms.append("".join(buf).strip())
                    ops.append(ch)
                    buf = []
                    i += 1
                    continue

            buf.append(ch)
            i += 1

        terms.append("".join(buf).strip())
        return terms, ops

    @staticmethod
    def _join_terms(terms: list[str], ops: list[str]) -> str:
        out = terms[0] if terms else ""
        for op, term in zip(ops, terms[1:]):
            out += f" {op} {term}"
        return out

    def measure(self, tex: str) -> int:
        try:
            return self._render_bytes(tex)[1]
        except Exception:
            return 10 ** 6

    def _choose_lines(self, terms: list[str], ops: list[str]) -> list[str]:
        """把长公式平衡地拆成 2 行；拆不动时原样返回。"""
        if len(terms) <= 1:
            return [self._join_terms(terms, ops)]

        candidates = []
        for k in range(1, len(terms)):
            left = self._join_terms(terms[:k], ops[:k - 1])
            prefix_op = ops[k - 1]
            right = prefix_op + " " + self._join_terms(terms[k:], ops[k:])
            wl = self.measure(left)
            wr = self.measure(right)
            candidates.append((max(wl, wr), wl, wr, [left, right]))

        if not candidates:
            return [self._join_terms(terms, ops)]

        candidates.sort(key=lambda x: x[0])
        best = candidates[0]

        # 若两行仍过宽，尝试三行（在两项切点 i<j 处断开）。
        if best[0] > EQ_MAX_PX and len(terms) >= 3:
            best3 = None
            for i in range(1, len(terms)):
                for j in range(i + 1, len(terms)):
                    l1 = self._join_terms(terms[:i], ops[:i - 1])
                    l2 = ops[i - 1] + " " + self._join_terms(terms[i:j], ops[i:j - 1])
                    l3 = ops[j - 1] + " " + self._join_terms(terms[j:], ops[j:])
                    mw = max(self.measure(l1), self.measure(l2), self.measure(l3))
                    if best3 is None or mw < best3[0]:
                        best3 = (mw, [l1, l2, l3])
            if best3 is not None and best3[0] < best[0]:
                return best3[1]

        return best[3]

    def render_display(self, tex: str):
        # 末尾 (1) / (2) 作为编号
        m = re.search(r"\s*\((\d+)\)\s*$", tex)
        number = m.group(1) if m else None
        body = tex[:m.start()] if m else tex

        prepared = self._prepare(body)
        try:
            _, full_w, full_h = self._render_bytes(prepared)
        except Exception as exc:
            print(f"  [warn] 独立公式渲染失败：{tex!r} ({exc})", file=sys.stderr)
            return {"html": f'<div class="equation no-number"><div class="eq-body">'
                            f'{self._fallback_html(tex)}</div></div>',
                    "number": number, "w": 0, "h": 0}

        terms, ops = self._split_terms(prepared)
        if full_w > EQ_MAX_PX and len(terms) > 1:
            lines = self._choose_lines(terms, ops)
        else:
            lines = [prepared]

        # 逐行渲染，再纵向拼成一张图，保证行距和字号一致。
        pil_images = []
        widths = []
        heights = []
        for line in lines:
            try:
                data, w, h = self._render_bytes(line)
            except Exception as exc:
                print(f"  [warn] 公式分行渲染失败：{line!r} ({exc})", file=sys.stderr)
                continue
            pil_images.append(Image.open(io.BytesIO(data)).convert("RGBA"))
            widths.append(w)
            heights.append(h)

        if not pil_images:
            return {"html": f'<div class="equation no-number"><div class="eq-body">'
                            f'{self._fallback_html(tex)}</div></div>',
                    "number": number, "w": 0, "h": 0}

        gap = max(2, int(self.dpi * 0.018))
        pad = max(2, int(self.dpi * 0.01))
        canvas_w = max(widths) + 2 * pad
        canvas_h = sum(heights) + gap * (len(heights) - 1) + 2 * pad
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        y = pad
        for im in pil_images:
            x = (canvas_w - im.width) // 2
            canvas.alpha_composite(im, (x, y))
            y += im.height + gap

        name = f"math_{short_hash(prepared + '|display')}.png"
        out_path = self.outdir / name
        if not out_path.exists():
            canvas.save(out_path, "PNG")

        width_mm = px_to_mm(canvas_w)
        style = ""
        if width_mm <= CONTENT_W_MM - 1:
            style = f' style="width:{width_mm:.2f}mm"'

        eqno = f'<div class="eqno">({number})</div>' if number else ""
        cls = "equation" if number else "equation no-number"
        html_str = (
            f'<div class="{cls}">'
            f'<div class="eq-body"><img src="{name}"{style} alt="公式 {esc(number or "")}" /></div>'
            f'{eqno}'
            f'</div>'
        )
        return {"html": html_str, "number": number,
                "w": canvas_w, "h": canvas_h, "lines": len(lines)}


# ---------------------------------------------------------------------------
# Markdown 预处理：公式占位符、指令、表格列宽顺序
# ---------------------------------------------------------------------------

def replace_inline_math_in_line(line: str, renderer: MathRenderer, inline_map: dict) -> str:
    # 跳过反引号代码片段
    parts = re.split(r"(`[^`]*`)", line)
    out = []
    for part in parts:
        if len(part) >= 2 and part.startswith("`") and part.endswith("`"):
            out.append(part)
            continue

        def repl(m):
            tex = m.group(1)
            token = INLINE_TOKEN.format(len(inline_map))
            inline_map[token] = renderer.render_inline(tex)["html"]
            return token

        part = re.sub(r"(?<!\\)\$(?!\$)([^$\n]+?)(?<!\\)\$", repl, part)
        out.append(part)
    return "".join(out)


def preprocess_markdown(text: str, renderer: MathRenderer):
    """返回 (markdown_text, display_html_map, inline_html_map, cols_overrides)。"""
    display_map: dict[str, str] = {}
    inline_map: dict[str, str] = {}
    cols_overrides: list = []
    pending_cols = None

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    in_fence = False
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # 代码块原样保留
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out.append(line)
            i += 1
            continue

        if in_fence:
            out.append(line)
            i += 1
            continue

        # 指令：<!-- cols: ... -->
        cols = parse_cols_marker(line)
        if cols is not None:
            pending_cols = cols
            i += 1
            continue

        # 指令：<!-- pagebreak -->
        if re.fullmatch(r"\s*<!--\s*pagebreak\s*-->\s*", line, re.I):
            out.extend(["", '<div class="pagebreak"></div>', ""])
            i += 1
            continue

        # 独立公式 $$...$$（可能跨行）
        if "$$" in line:
            buf = line
            while buf.count("$$") < 2 and i + 1 < len(lines):
                i += 1
                buf += "\n" + lines[i]

            def display_repl(m):
                tex = m.group(1).strip()
                token = DISPLAY_TOKEN.format(len(display_map))
                display_map[token] = renderer.render_display(tex)["html"]
                return "\n\n" + token + "\n\n"

            new_line = re.sub(r"\$\$(.+?)\$\$", display_repl, buf, flags=re.S)
            out.append(new_line)
            i += 1
            continue

        # 行内公式 $...$
        if "$" in line:
            line = replace_inline_math_in_line(line, renderer, inline_map)

        # 记录表格出现顺序，用于把 cols 标记映射到对应表格
        # （兼容有/无前导竖线的 Markdown 表格）
        if "|" in stripped and i + 1 < len(lines):
            if looks_like_table_separator(lines[i + 1]):
                cols_overrides.append(pending_cols)
                pending_cols = None

        out.append(line)
        i += 1

    # 若最后一个 cols 标记后面没有表格，也保留（无害）
    if pending_cols is not None:
        cols_overrides.append(pending_cols)

    return "\n".join(out), display_map, inline_map, cols_overrides


# ---------------------------------------------------------------------------
# HTML 后处理
# ---------------------------------------------------------------------------

def strip_title_and_metadata(soup: BeautifulSoup):
    """把第一个 h1 与紧随其后的作者/课程/日期段落包成 titleblock。"""
    h1 = soup.find("h1")
    if h1 is None:
        return None, None, None

    title = h1.get_text(" ", strip=True).strip()
    nxt = h1.find_next_sibling()

    meta_p = None
    if isinstance(nxt, Tag) and nxt.name == "p":
        t = nxt.get_text(" ", strip=True)
        if ("学生" in t or "作者" in t or "课程" in t or "日期" in t):
            meta_p = nxt

    author = date = None
    if meta_p is not None:
        mt = meta_p.get_text("\n", strip=True)
        m = re.search(r"(?:学生|作者)[：:]\s*([^（(\n]+)", mt)
        if m:
            author = m.group(1).strip()
        m = re.search(r"日期[：:]\s*(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?)", mt)
        if m:
            date = m.group(1).strip()

    header = soup.new_tag("header")
    header["class"] = "titleblock"
    h1.extract()
    h1["class"] = "doc-title"
    header.append(h1)
    if meta_p is not None:
        meta_p.extract()
        meta_p["class"] = "meta"
        header.append(meta_p)
    # 不再画标题下方的横线：摘要块自身已有上/下细线，避免出现双线。
    soup.insert(0, header)
    return title, author, date


def mark_abstract(soup: BeautifulSoup):
    h2 = None
    for h in soup.find_all("h2"):
        if h.get_text(" ", strip=True).replace(" ", "") in ("摘要", "Abstract", "ABSTRACT"):
            h2 = h
            break
    if h2 is None:
        return

    section = soup.new_tag("section")
    section["class"] = "abstract"
    h2.insert_before(section)

    node = h2
    while node is not None:
        nxt = node.next_sibling
        if isinstance(node, Tag) and node.name in ("h1", "h2"):
            if node is not h2:
                break
        section.append(node.extract())
        node = nxt

    # 摘要内“关键词”段落
    for p in section.find_all("p"):
        t = p.get_text(" ", strip=True)
        if t.startswith("关键词") or t.startswith("关键字") or t.startswith("Keywords"):
            classes = list(p.get("class", []))
            if "keywords" not in classes:
                p["class"] = classes + ["keywords"]


def mark_references(soup: BeautifulSoup):
    for p in soup.find_all("p"):
        if re.match(r"^\[\d+\]", p.get_text(" ", strip=True)):
            classes = list(p.get("class", []))
            if "ref" not in classes:
                p["class"] = classes + ["ref"]


def copy_image(src: str, md_dir: Path, temp_dir: Path) -> str:
    if re.match(r"^(https?:|//|data:)", src, re.I):
        die(f"不支持外部图片（PDF 构建必须离线）：{src}")
    p = Path(src)
    if not p.is_absolute():
        p = (md_dir / p).resolve()
    if not p.exists():
        print(f"  [warn] 图片不存在，保留原路径：{src}", file=sys.stderr)
        return src
    dest_name = f"img_{short_hash(str(p))}{p.suffix.lower()}"
    dest = temp_dir / dest_name
    if not dest.exists():
        shutil.copy2(p, dest)
    return dest_name


def mark_figures(soup: BeautifulSoup, md_dir: Path, temp_dir: Path):
    for img in list(soup.find_all("img")):
        classes = list(img.get("class", []))
        if "imath" in classes:
            continue
        if img.find_parent(class_="equation") is not None:
            continue

        src = img.get("src", "")
        if not src:
            continue
        alt = (img.get("alt") or "").strip()
        new_src = copy_image(src, md_dir, temp_dir)
        img["src"] = new_src

        # 图题：优先 alt；否则看图片所在段落之后、仅含斜体的一行。
        caption = alt
        parent_p = img.find_parent("p")
        next_p = parent_p.find_next_sibling() if parent_p is not None else img.find_next_sibling()
        while isinstance(next_p, NavigableString) and not str(next_p).strip():
            next_p = next_p.next_sibling
        if not caption and isinstance(next_p, Tag) and next_p.name == "p":
            em = next_p.find(["em", "i"])
            if em is not None and len(next_p.get_text(" ", strip=True)) < 120:
                caption = em.get_text(" ", strip=True)
                next_p.extract()

        fig = soup.new_tag("figure")
        fig["class"] = "figure"
        img.replace_with(fig)
        fig.append(img)
        img["class"] = classes + ["figure-img"]

        if caption:
            cap = soup.new_tag("figcaption")
            cap.string = caption
            fig.append(cap)

        parent = fig.parent
        if isinstance(parent, Tag) and parent.name == "p":
            has_text = bool("".join(
                str(c) for c in parent.contents if isinstance(c, NavigableString)
            ).strip())
            tags = [c for c in parent.contents if isinstance(c, Tag)]
            if not has_text and len(tags) == 1:
                parent.replace_with(fig)


# ---- 表格 -------------------------------------------------------------

def table_cells(tr: Tag):
    return tr.find_all(["th", "td"], recursive=False)


def infer_widths(table: Tag, ncols: int) -> list[float]:
    """按“表头至少能排下 + 内容典型宽度”估算列宽，再把余量分给文本列。

    旧版只看内容最大长度，容易把长表头（如“改写 24（解析/非空）”）压到 7%，
    也会让只有两位数的数值列占掉 45%。这里改为：
      * need = max(表头宽度, 内容 p75/中位数/均值)
      * 数值列设宽度上限，但绝不小于表头需求
      * 剩余宽度按文本列的典型内容长度分配
    """
    rows = table.find_all("tr")
    body_rows = [r for r in rows if r.find_parent("tbody") is not None]
    if not body_rows:
        body_rows = rows[1:]

    headers: list[str] = []
    for j in range(ncols):
        headers.append("")
    first_cells = table_cells(rows[0]) if rows else []
    for j, cell in enumerate(first_cells[:ncols]):
        headers[j] = cell.get_text(" ", strip=True)

    numeric_col = [False] * ncols
    content_units: list[float] = []
    flex: list[float] = []
    header_need_pct: list[float] = []

    # 8.7pt 字号下半个全角字约 1.55mm；再加左右 padding。
    unit_mm = 1.55
    pad_mm = 3.0

    for j in range(ncols):
        vals = []
        for tr in body_rows:
            cells = table_cells(tr)
            if j < len(cells):
                txt = cells[j].get_text(" ", strip=True)
                vals.append(txt)
        nonempty = [v for v in vals if v]
        if nonempty:
            hit = sum(1 for v in nonempty
                      if NUMERIC_CELL_RE.match(v) and any(ch.isdigit() for ch in v))
            numeric_col[j] = hit >= max(1, int(len(nonempty) * 0.6))

        lens = sorted(max(1, cjk_width(v)) for v in nonempty) or [4]
        p75 = lens[min(len(lens) - 1, int(len(lens) * 0.75))]
        median = lens[len(lens) // 2]
        mean = sum(lens) / len(lens)
        header_units = max(1, cjk_width(headers[j]))

        # 不能被拆开的 token（FilmDB、text-to-SQL、[0.0833, 0.4167]）必须放得下。
        token_units = 0
        for v in nonempty:
            for m in NOWRAP_RE.finditer(v):
                token_units = max(token_units, cjk_width(m.group(0)))

        # 长文本列用 p75/中位数/均值，但统一设上限，避免长单元格吃掉整张表。
        # 18 个半角单位约 28mm，足够排 9 个汉字或一个常见英文标识符。
        content_cap = 18.0
        need_units = max(
            header_units * 0.95,
            min(p75, content_cap),
            min(median * 1.05, content_cap),
            min(mean * 0.95, content_cap),
            min(token_units, 24.0),
            4.0,
        )
        content_units.append(need_units)
        header_need_pct.append((header_units * unit_mm + pad_mm) / CONTENT_W_MM * 100.0)

        if numeric_col[j]:
            flex.append(1.2)
        else:
            flex.append(max(1.0, (p75 or 4) ** 0.7))

    need_mm = [u * unit_mm + pad_mm for u in content_units]
    header_min_mm = [p / 100.0 * CONTENT_W_MM for p in header_need_pct]
    # 硬下限：表头一行放得下，且典型内容/不可拆 token 放得下。
    min_mm = [max(h, n) for h, n in zip(header_min_mm, need_mm)]

    total_min = sum(min_mm)
    if total_min < CONTENT_W_MM:
        extra = CONTENT_W_MM - total_min
        fsum = sum(flex) or 1.0
        widths_mm = [m + extra * f / fsum for m, f in zip(min_mm, flex)]
    else:
        # 极窄多列表格：只能按比例压缩
        widths_mm = [m * CONTENT_W_MM / total_min for m in min_mm]

    # 数值列设上限，但绝不压到表头/内容下限以下。
    for j in range(ncols):
        if numeric_col[j]:
            cap = 30.0 if ncols <= 2 else (22.0 if ncols == 3 else 15.0)
            cap_pct = max(cap, header_need_pct[j] + 1.0)
            cap_mm = cap_pct / 100.0 * CONTENT_W_MM
            widths_mm[j] = min(widths_mm[j], max(cap_mm, min_mm[j]))

    # 只有两列的“名称 | 数字”表：数字列约 1/3，避免左列过宽。
    if (ncols == 2 and numeric_col[1] and not numeric_col[0]
            and min_mm[0] <= CONTENT_W_MM * 0.68
            and min_mm[1] <= CONTENT_W_MM * 0.32):
        widths_mm = [CONTENT_W_MM * 0.68, CONTENT_W_MM * 0.32]
    elif (ncols == 2 and numeric_col[0] and not numeric_col[1]
            and min_mm[1] <= CONTENT_W_MM * 0.68
            and min_mm[0] <= CONTENT_W_MM * 0.32):
        widths_mm = [CONTENT_W_MM * 0.32, CONTENT_W_MM * 0.68]

    # 精确调整到 166mm：多退少补，但任何列不低于 min_mm。
    for _ in range(20):
        s = sum(widths_mm)
        if abs(s - CONTENT_W_MM) < 0.05:
            break
        if s < CONTENT_W_MM:
            extra = CONTENT_W_MM - s
            free = [i for i in range(ncols) if widths_mm[i] > min_mm[i] + 1e-6]
            if not free:
                free = list(range(ncols))
            fsum = sum(flex[i] for i in free) or 1.0
            for i in free:
                widths_mm[i] += extra * flex[i] / fsum
        else:
            excess = s - CONTENT_W_MM
            free = [i for i in range(ncols) if widths_mm[i] > min_mm[i] + 1e-6]
            room = sum(widths_mm[i] - min_mm[i] for i in free)
            if room <= 1e-6:
                break
            for i in free:
                widths_mm[i] -= excess * (widths_mm[i] - min_mm[i]) / room

    # 兜底：极端情况下仍超宽，按比例压到 100%。
    s = sum(widths_mm)
    if s > CONTENT_W_MM + 0.05:
        widths_mm = [w * CONTENT_W_MM / s for w in widths_mm]

    pct = [w / CONTENT_W_MM * 100.0 for w in widths_mm]
    if os.environ.get("DEBUG_WIDTHS"):
        print(f"  [widths] hdr={headers} numeric={numeric_col}")
        print(f"           need={['%.1f' % x for x in need_mm]} "
              f"min={['%.1f' % x for x in min_mm]} "
              f"w={['%.1f' % x for x in widths_mm]}")
    rounded = [round(p, 1) for p in pct]
    rounded[-1] = round(100.0 - sum(rounded[:-1]), 1)
    return rounded


def protect_header_parentheses(soup: BeautifulSoup, table: Tag):
    """表头中的“（解析/非空）”整体不拆，允许在空格处换行。"""
    pat = re.compile(r"(（[^（）\n]{1,24}）|\([^()\n]{1,24}\))")
    for th in table.find_all("th"):
        for s in list(th.find_all(string=True)):
            if s.parent is not None and s.parent.name in ("code", "span"):
                continue
            text = str(s)
            matches = list(pat.finditer(text))
            if not matches:
                continue
            parts = []
            last = 0
            for m in matches:
                if m.start() > last:
                    parts.append(("text", text[last:m.start()]))
                parts.append(("tok", m.group(0)))
                last = m.end()
            if last < len(text):
                parts.append(("text", text[last:]))
            for kind, val in parts:
                if kind == "tok":
                    sp = soup.new_tag("span")
                    sp["class"] = "nowrap"
                    sp.string = val
                    s.insert_before(sp)
                else:
                    s.insert_before(NavigableString(val))
            s.extract()


def protect_nowrap(soup: BeautifulSoup, table: Tag):
    for cell in table.find_all(["th", "td"]):
        for s in list(cell.find_all(string=True)):
            parent = s.parent
            if parent is not None and parent.name in ("code", "span"):
                continue
            text = str(s)
            if not text.strip():
                continue
            matches = list(NOWRAP_RE.finditer(text))
            if not matches:
                continue
            parts = []
            last = 0
            for m in matches:
                if m.start() > last:
                    parts.append(("text", text[last:m.start()]))
                parts.append(("tok", m.group(0)))
                last = m.end()
            if last < len(text):
                parts.append(("text", text[last:]))

            new_nodes = []
            for kind, val in parts:
                if kind == "tok" and len(val) <= 42:
                    sp = soup.new_tag("span")
                    sp["class"] = "nowrap"
                    sp.string = val
                    new_nodes.append(sp)
                else:
                    new_nodes.append(NavigableString(val))
            for n in new_nodes:
                s.insert_before(n)
            s.extract()


def apply_tables(soup: BeautifulSoup, cols_overrides: list):
    tables = soup.find_all("table")
    for idx, table in enumerate(tables):
        rows = table.find_all("tr")
        if not rows:
            continue
        ncols = max(len(table_cells(tr)) for tr in rows)
        if ncols == 0:
            continue

        # 列宽：显式标记优先，否则按内容推断
        marker = cols_overrides[idx] if idx < len(cols_overrides) else None
        widths = normalize_widths(marker) if marker else infer_widths(table, ncols)
        if len(widths) < ncols:
            widths = infer_widths(table, ncols)

        # 对齐：markdown 的 ---: 已在 inline style 中；这里再按数值列补 class
        numeric_col = [True] * ncols
        body_rows = table.find_all("tbody")[0].find_all("tr") if table.find("tbody") else rows[1:]
        for j in range(ncols):
            vals = []
            for tr in body_rows:
                cells = table_cells(tr)
                if j < len(cells):
                    vals.append(cells[j].get_text(" ", strip=True))
            vals = [v for v in vals if v]
            hit = sum(1 for v in vals if NUMERIC_CELL_RE.match(v) and any(ch.isdigit() for ch in v))
            numeric_col[j] = bool(vals) and hit >= max(1, int(len(vals) * 0.6))

        for tr in rows:
            cells = table_cells(tr)
            for j, cell in enumerate(cells):
                if j < len(numeric_col) and numeric_col[j]:
                    classes = list(cell.get("class", []))
                    if "align-right" not in classes:
                        cell["class"] = classes + ["align-right"]

        protect_header_parentheses(soup, table)
        protect_nowrap(soup, table)

        # colgroup
        colgroup = soup.new_tag("colgroup")
        for w in widths[:ncols]:
            col = soup.new_tag("col")
            col["style"] = f"width:{w:.1f}%"
            colgroup.append(col)
        table.insert(0, colgroup)

        # 表题：紧邻表格之前的“表 N ...”
        caption = None
        prev = table.previous_sibling
        while isinstance(prev, NavigableString) and not str(prev).strip():
            prev = prev.previous_sibling
        if isinstance(prev, Tag) and prev.name == "p":
            t = prev.get_text(" ", strip=True)
            if re.match(r"^(表|Table)\s*\d+", t, re.I) and len(t) <= 90:
                caption = prev.extract()

        block = soup.new_tag("div")
        block["class"] = "table-block"
        table.insert_before(block)
        if caption is not None:
            caption["class"] = "table-caption"
            block.append(caption)
        block.append(table.extract())


# ---------------------------------------------------------------------------
# HTML 组装
# ---------------------------------------------------------------------------

def load_css(css_path: Path | None) -> str:
    if css_path and css_path.exists():
        return read_text(css_path)
    default = Path(__file__).with_name("report.css")
    if default.exists():
        return read_text(default)
    return FALLBACK_CSS


def build_html(md_text: str, md_path: Path, temp_dir: Path, css: str):
    renderer = MathRenderer(temp_dir)
    processed, display_map, inline_map, cols_overrides = preprocess_markdown(md_text, renderer)

    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "attr_list", "md_in_html", "sane_lists"],
        output_format="html5",
    )
    body = md.convert(processed)

    # 先替换独立公式（可能被 <p> 包住），再替换行内公式
    for token, html_str in display_map.items():
        body = re.sub(rf"<p>\s*{re.escape(token)}\s*</p>", lambda _m, h=html_str: h, body)
        body = body.replace(token, html_str)
    for token, html_str in inline_map.items():
        body = body.replace(token, html_str)

    # 行内公式后面紧跟的中文标点必须与公式同处一行，避免“，”落到行首。
    body = re.sub(
        r'(<img class="imath"[^>]*>)([，。；：、）》】」』！？％…])',
        r'<span class="nowrap">\1\2</span>',
        body,
    )

    soup = BeautifulSoup(body, "html.parser")

    title, author, date = strip_title_and_metadata(soup)
    mark_abstract(soup)
    mark_references(soup)
    mark_figures(soup, md_path.parent, temp_dir)
    apply_tables(soup, cols_overrides)

    body_html = str(soup)
    title = title or md_path.stem
    author = author or ""
    date = date or datetime.date.today().isoformat()

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="author" content="{esc(author)}" />
<title>{esc(title)}</title>
<style>
{css}
</style>
</head>
<body>
{body_html}
</body>
</html>
"""
    return doc, title, author, date, len(soup.find_all("img"))


# ---------------------------------------------------------------------------
# Edge 打印 + PyMuPDF 页眉页脚
# ---------------------------------------------------------------------------

def find_edge() -> Path:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for p in candidates:
        if p.exists():
            return p
    die("找不到 Microsoft Edge，请安装或修改 find_edge() 中的路径。")


def print_with_edge(html_path: Path, raw_pdf: Path, timeout: int = 180):
    edge = find_edge()
    profile = tempfile.mkdtemp(prefix="edge_profile_")
    if raw_pdf.exists():
        raw_pdf.unlink()

    cmd = [
        str(edge),
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        "--no-first-run",
        "--disable-extensions",
        "--allow-file-access-from-files",
        f"--user-data-dir={profile}",
        "--run-all-compositor-stages-before-draw",
        "--virtual-time-budget=6000",
        f"--print-to-pdf={raw_pdf}",
        html_path.resolve().as_uri(),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    finally:
        shutil.rmtree(profile, ignore_errors=True)

    if not raw_pdf.exists() or raw_pdf.stat().st_size == 0:
        tail = (proc.stderr or proc.stdout or "")[-2000:]
        die(f"Edge 未能生成 PDF。\n命令行：{' '.join(cmd)}\n输出：\n{tail}")
    return proc


def make_short_title(title: str, font: "fitz.Font", max_width: float) -> str:
    s = title.strip()
    if font.text_length(s, fontsize=8.2) <= max_width:
        return s
    while len(s) > 4 and font.text_length(s + "…", fontsize=8.2) > max_width:
        s = s[:-1]
    s = s.rstrip("，。；：、）》】」』 　")
    return s + "…"


def stamp_pdf(raw_pdf: Path, out_pdf: Path, title: str, author: str, date: str):
    doc = fitz.open(raw_pdf)
    font_path = Path(r"C:\Windows\Fonts\simhei.ttf")
    if not font_path.exists():
        font_path = Path(r"C:\Windows\Fonts\msyh.ttc")

    font = fitz.Font(fontfile=str(font_path))
    page_w = doc[0].rect.width
    page_h = doc[0].rect.height
    left = MARGIN_PT
    right = page_w - MARGIN_PT
    header_baseline = 33.5
    rule_y = 44.0
    header_color = (0.38, 0.38, 0.38)
    footer_color = (0.32, 0.32, 0.32)

    short_title = make_short_title(title, font, max_width=(right - left) * 0.62)

    for idx, page in enumerate(doc):
        # 页眉：第 2 页起
        if idx >= 1:
            page.insert_text(
                (left, header_baseline),
                short_title,
                fontsize=8.2,
                fontfile=str(font_path),
                fontname="hei",
                color=header_color,
            )
            page.insert_textbox(
                fitz.Rect(left + (right - left) * 0.55, 20, right, 42),
                date,
                fontsize=8.2,
                fontfile=str(font_path),
                fontname="hei",
                color=header_color,
                align=fitz.TEXT_ALIGN_RIGHT,
            )
            page.draw_line(
                fitz.Point(left, rule_y),
                fitz.Point(right, rule_y),
                color=(0.62, 0.62, 0.62),
                width=0.45,
            )

        # 页脚：所有页
        page.insert_textbox(
            fitz.Rect(left, page_h - 31, right, page_h - 15),
            f"第 {idx + 1} 页",
            fontsize=8.4,
            fontfile=str(font_path),
            fontname="hei",
            color=footer_color,
            align=fitz.TEXT_ALIGN_CENTER,
        )

    doc.set_metadata({
        "title": title,
        "author": author or "",
        "subject": "CS213 数据库原理 Project 2",
        "keywords": "数据库设计; 电影推荐; PostgreSQL; 自然语言查询",
        "creator": "build_report.py",
        "producer": "Microsoft Edge headless + PyMuPDF",
    })

    tmp_out = out_pdf.with_name(out_pdf.stem + ".stamped.tmp.pdf")
    doc.save(tmp_out, garbage=4, deflate=True)
    doc.close()
    os.replace(tmp_out, out_pdf)


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def verify_pdf(pdf_path: Path, title: str):
    doc = fitz.open(pdf_path)
    pages = doc.page_count
    page_w = doc[0].rect.width
    page_h = doc[0].rect.height
    print(f"[verify] 页数：{pages}；页面尺寸：{page_w:.1f} x {page_h:.1f} pt "
          f"({page_w / PT_PER_INCH * MM_PER_INCH:.0f} x {page_h / PT_PER_INCH * MM_PER_INCH:.0f} mm)")

    img_count = sum(len(page.get_images(full=True)) for page in doc)
    print(f"[verify] 嵌入图片对象：{img_count}")

    bad_starts = []
    overflow = []
    all_text = []
    right = page_w - MARGIN_PT
    for pno, page in enumerate(doc):
        text = page.get_text("text")
        all_text.append(text)

        # 逐行检查行首标点。若该行左侧紧邻一张行内公式图片，
        # 则视觉行实际以公式开头，逗号并非行首，跳过。
        image_rects = []
        try:
            for info in page.get_image_info():
                image_rects.append(info.get("bbox"))
        except Exception:
            image_rects = []

        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                txt = "".join(sp.get("text", "") for sp in line.get("spans", [])).strip()
                if not txt or txt[0] not in FORBIDDEN_LINE_START:
                    continue
                lx0, ly0, lx1, ly1 = line["bbox"]
                preceded_by_image = False
                for rect in image_rects:
                    if rect is None:
                        continue
                    ix0, iy0, ix1, iy1 = rect
                    if iy0 < ly1 and iy1 > ly0 and ix1 <= lx0 + 3.0:
                        preceded_by_image = True
                        break
                if not preceded_by_image:
                    bad_starts.append((pno + 1, txt[:60]))

        for block in page.get_text("blocks"):
            x0, y0, x1, y1 = block[:4]
            # 排除页眉/页脚
            if y0 < 55 or y1 > page_h - 45:
                continue
            if x1 > right + 3:
                overflow.append((pno + 1, round(x1, 1), block[4][:50].replace("\n", " ")))

    full = "\n".join(all_text)
    if "Film DB" in full:
        print("[verify] 警告：正文出现 'Film DB'（FilmDB 被拆开）")
    if "FilmDB" not in full:
        print("[verify] 警告：未找到 'FilmDB'，请检查标题/正文")
    if bad_starts:
        print(f"[verify] 警告：{len(bad_starts)} 行以中文标点开头（前 8 条）：")
        for pno, txt in bad_starts[:8]:
            print(f"    p{pno}: {txt!r}")
    else:
        print("[verify] 中文标点行首检查：通过")
    if overflow:
        print(f"[verify] 警告：{len(overflow)} 个文本块超出右边距（前 5 条）：")
        for item in overflow[:5]:
            print(f"    p{item[0]}: x1={item[1]} {item[2]!r}")
    else:
        print("[verify] 右边距溢出检查：通过")

    if pages >= 2:
        p1 = doc[0].get_text("text")
        if title[:6] in p1:
            print("[verify] 第 1 页标题块：存在")
    doc.close()
    return pages


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        description="中文 Markdown -> 学术风格 A4 PDF（Edge headless + PyMuPDF）"
    )
    parser.add_argument("input", help="输入 Markdown 文件")
    parser.add_argument("output", help="输出 PDF 文件")
    parser.add_argument("--css", default=None, help="自定义 CSS 文件（默认 report.css）")
    parser.add_argument("--keep-temp", action="store_true", help="保留中间 HTML/图片目录")
    parser.add_argument("--skip-verify", action="store_true", help="跳过 PDF 校验输出")
    args = parser.parse_args(argv)

    md_path = Path(args.input).expanduser().resolve()
    out_path = Path(args.output).expanduser().resolve()
    if not md_path.exists():
        die(f"输入文件不存在：{md_path}")
    if md_path.suffix.lower() not in (".md", ".markdown", ".txt"):
        print(f"  [warn] 输入扩展名不常见：{md_path.suffix}", file=sys.stderr)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    css_path = Path(args.css).expanduser().resolve() if args.css else None
    css = load_css(css_path)

    temp_dir = Path(tempfile.mkdtemp(prefix="build_report_"))
    success = False
    try:
        print(f"[1/5] 读取 Markdown：{md_path}")
        md_text = read_text(md_path)

        print("[2/5] 渲染公式并转换 HTML ...")
        html_doc, title, author, date, img_tags = build_html(md_text, md_path, temp_dir, css)

        html_path = temp_dir / "index.html"
        write_text(html_path, html_doc)
        print(f"      生成 HTML：{html_path}（{len(html_doc) / 1024:.1f} KB，{img_tags} 个 img 标签）")

        print("[3/5] Edge headless 打印 PDF ...")
        raw_pdf = temp_dir / "raw.pdf"
        proc = print_with_edge(html_path, raw_pdf)

        print("[4/5] PyMuPDF 添加页眉/页脚与元数据 ...")
        stamp_pdf(raw_pdf, out_path, title, author, date)

        print(f"[5/5] 完成：{out_path}")
        if not args.skip_verify:
            verify_pdf(out_path, title)

        print(f"      标题：{title}")
        if author:
            print(f"      作者：{author}")
        if date:
            print(f"      日期：{date}")
        # Edge 会输出若干无害错误，只有 PDF 不存在时才视为失败。
        err = (proc.stderr or "").strip()
        if err and not raw_pdf.exists():
            print(err[-1000:], file=sys.stderr)

        success = True
    finally:
        if success and not args.keep_temp:
            shutil.rmtree(temp_dir, ignore_errors=True)
        elif not success:
            print(f"中间文件保留在：{temp_dir}", file=sys.stderr)


if __name__ == "__main__":
    main()
