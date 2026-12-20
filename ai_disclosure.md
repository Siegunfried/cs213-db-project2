# AI 使用与外部依赖披露

## 1. AI 使用

- **使用工具：** AI 编程助手。
- **使用方式：** 协助编写和修改 Python 脚本（`load_filmdb.py`、`build_dataset.py`、`generate_data.py`、`backfill_tmdb.py`、`movielens_import.py`、`run_experiments.py`、`run_movielens_eval.py`、`run_query_plans.py`、`make_figures.py`、`nlq.py`、`fill_report.py`、`build_report.py`）、SQL（`schema.sql`、`queries.sql`）、ERD 和报告初稿，并协助排查导入和约束问题。
- **核对情况：** 提交前应运行 `bash reproduce.sh`，检查 schema 和 SQL，核对数据来源并复查报告；提交内容由学生本人负责。
- **查询时不调用 AI：** `nlq.py` 是确定性的规则/槽位实现，回答问题时不会调用 LLM 或外部服务。
- **结果来源：** `report.pdf`、`report_final.md`、`experiments.md` 和 `results/` 中的数字均来自本地 PostgreSQL 16 的实际查询，没有编造查询结果。

## 2. 外部依赖

| 依赖 | 版本/作用 | 许可/说明 |
|---|---|---|
| PostgreSQL | 16（Docker 镜像 `postgres:16` / `postgres:16-alpine`） | PostgreSQL Licence |
| `intarray` 扩展 | 快速求 `int[]` 交集（`&`、`icount`） | PostgreSQL contrib 自带 |
| Python | 3.11 | PSF Licence |
| `psycopg2` | 2.9.13，PostgreSQL 驱动 | LGPL |
| `requests` | 仅 `build_dataset.py --refresh` 使用 | Apache-2.0 |
| `numpy` / `scipy` | bootstrap、Wilcoxon 统计检验 | BSD-3-Clause |
| `matplotlib` | 报告图和公式渲染 | PSF/Matplotlib licence |
| `markdown` / `beautifulsoup4` / `PyMuPDF` | 报告 HTML/PDF 生成 | BSD / MIT / AGPL-3.0（仅工具） |
| Docker | 容器运行时 | Docker terms |

没有使用付费 API、TMDb API key 或专有数据。

## 3. 数据来源

| 数据 | 来源 | 真实/合成 |
|---|---|---|
| 原始电影、人物、演职员、国家、别名、论坛表 | 课程提供的 `05_数据与代码/filmdb.sql`（SQLite dump） | **真实** |
| 2,582 部新片及其元数据/演职员 | TMDb 5000 公开 GitHub 镜像 `carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis`（Kaggle "TMDB 5000 Movie Dataset"） | **真实** TMDb 元数据 |
| 208 部新片（191 部 2018–2025 中国/华语片 + 17 部冯小刚作品） | Wikidata Query Service，CC0 | **真实** |
| 30 个合成用户 | 由 `generate_data.py` 按 12 组偏好生成 | **合成** |
| 504 条合成反馈（72 条留出） | 由 `generate_data.py` 生成 | **合成** |
| MovieLens `ml-latest-small` | 610 用户 / 100,836 条评分，映射到 FilmDB | **真实**；保留 550 用户、40,167 条反馈 |
| TMDb 5000 重复行 | 用于给 2,027 部旧片回填类型/简介 | **真实** TMDb 元数据 |

- **外部 ID 是真实的：** `movies.external_id` 对 `source='tmdb'` 是 TMDb movie id，对 `source='wikidata'` 是 Wikidata QID；原 FilmDB 行 `source='filmdb'`、`external_id=NULL`，没有编造 ID。
- **真实/合成比例：** 电影/人物/演职员 100% 真实，0 部合成电影；MovieLens 用户和反馈是真实的；30 个合成用户只用于冷启动和纯负反馈演示。
- **数据清洗：** SQLite `E'...\n...'` 字面量（`alt_titles` 中 39 条）经解析和规范化；runtime 0/异常值置空；合并 2 组完全重复的继承电影；2,042 条 TMDb 重复行在新片导入时跳过，随后用于旧片回填。细节见 `README.md`、`experiments.md` 和 `data/source_summary.json`。

## 4. 代码与数据来源

- 处理后的 `data/new_movies.csv` 和 `data/tmdb_backfill.csv` 是加载脚本的正式输入。TMDb 原始文件可用 `python build_dataset.py --refresh` 或 `python backfill_tmdb.py --build` 重新下载；MovieLens 原始文件在 `data/raw/movielens/`。
- `data/movielens_mapping.csv` 记录了每条 MovieLens—FilmDB 匹配（`tmdb_id` 或 `title_year`）以及未匹配的行。
- 课程 FilmDB dump 由 `load_filmdb.py` 查找：原课程目录 `SUSTech_Tools/课程资料/CS213_数据库原理/05_数据与代码/filmdb.sql`，或存在时的 `../05_数据与代码/filmdb.sql`；加载脚本不修改原文件。

## 5. 提交说明

本项目为个人提交，AI 使用情况已按课程要求披露。如老师另有课程特定的声明要求，请按老师要求补充。
