# CS213 数据库原理（H）Project 2：电影相似度与推荐

仓库：https://github.com/Siegunfried/cs213-db-project2

本项目在 PostgreSQL 16 上增强 FilmDB，新增 2,790 部真实电影（含 192 部 2018 年以来的中国/华语电影），并从 TMDb 重复行回填 2,027 部旧片的类型/简介；实现**基于 SQL 的电影相似度查询**、**基于正负反馈的 Top-10 推荐**、**MovieLens 真实反馈评价**和可选的**中英文自然语言查询**接口。

## 1. 目录结构

| 文件 | 作用 |
|---|---|
| `schema.sql` | PostgreSQL DDL：增强后的 FilmDB、约束、索引、相似度函数、`movie_features` 与 `item_similarity` 物化视图 |
| `load_filmdb.py` | 解析并导入原始 SQLite dump（`filmdb.sql`），清洗 `E'...'` 转义字符串、修正 runtime、合并继承的重复电影 |
| `build_dataset.py` | 从 TMDb 5000 公开镜像和 Wikidata 构建 `data/new_movies.csv` |
| `generate_data.py` | 导入新电影/类型/国家/导演/演员，生成 30 个合成用户与 504 条正负反馈 |
| `backfill_tmdb.py` | 用 TMDb 重复行为 2,027 部旧片回填类型/简介/评分；`--build` 生成 CSV，`--import` 写库 |
| `movielens_import.py` | 把 MovieLens `ml-latest-small` 映射到 FilmDB，导入真实用户/反馈，按时间留出最新 3 条正反馈 |
| `queries.sql` | 相似电影、内容推荐、Item-CF、混合推荐、热门基线 SQL（支持参数化权重） |
| `run_experiments.py` | 实际执行合成用户实验，输出 `results/` 下的 CSV/JSON |
| `run_movielens_eval.py` | 在 MovieLens 真实用户上评价四种方法，做 bootstrap/Wilcoxon、调参与消融 |
| `run_query_plans.py` | 采集 `EXPLAIN (ANALYZE, BUFFERS)` 计划与查询时间 |
| `make_figures.py` | 生成报告图：pipeline、数据覆盖、方法对比、参数敏感性、消融 |
| `nlq.py` | 规则/模板式 NL→SQL，覆盖 15 个中英文示例问题 |
| `nlq_slots.py` | 槽位填充式 NL→SQL（多方法对比用），复用同一批 SQL 构造器 |
| `eval_nlq_compare.py` | 在 24 个改写问句上比较规则法与槽位法的覆盖率 |
| `data/` | 处理后的数据：`new_movies.csv`、`tmdb_backfill.csv`、`movielens_mapping.csv`、构建/回填/导入报告 |
| `data/raw/` | 原始 TMDb 与 MovieLens 文件（`data/raw/movielens/ml-latest-small/`） |
| `report_final.md` | **最终中文报告源文件（论文格式）** |
| `report.pdf` | **最终中文报告 PDF（提交主版本）** |
| `report_zh.pdf` | 最终报告的副本（与 `report.pdf` 相同） |
| `archive/report_zh.md` | 旧版中文报告（保留作对照） |
| `report_final_filled.md` | 由 `fill_report.py` 填充结果后的报告源文件 |
| `build_report.py` / `report.css` | Markdown → HTML → PDF 流水线（Edge headless + PyMuPDF 页眉页脚） |
| `fill_report.py` | 把 `results/` 中的数字填入 `report_final.md` 的 `{{TOKEN}}` |
| `erd.md` / `erd.png` | Mermaid ER 图、键与函数依赖 / 核心 ER 图 |
| `figures/` | 报告使用的 PNG 图 |
| `results/` | 实际查询输出（相似度、推荐、逐用户评价、调参、消融、NLQ、查询计划） |
| `reproduce.sh` | 一键复现脚本（Docker + 全部步骤） |
| `experiments.md` | 旧版实验记录（保留作参考；最终数字以 `results/` 和 `report.pdf` 为准） |
| `ai_disclosure.md` | AI 使用、外部依赖、数据来源、真实/合成数据说明 |
| `requirements.txt` | Python 依赖 |

## 2. 环境与依赖

- Docker（本机验证版本 29.7.2）
- Python 3.11，依赖见 `requirements.txt`：
  `psycopg2-binary`、`requests`、`numpy`、`scipy`、`matplotlib`、`markdown`、`beautifulsoup4`、`PyMuPDF`
- PostgreSQL 16（容器 `postgres:16` 或 `postgres:16-alpine`；需要 `intarray` 扩展，官方镜像自带）
- 端口：`5433`；数据库 `cs213p2`；用户 `postgres`；密码 `postgres`
- 连接串：`postgresql://postgres:postgres@localhost:5433/cs213p2`

## 3. 一键复现

在 Git Bash（Windows）或 Linux/macOS shell 中：

```bash
cd "数据库原理/Project2"
pip install -r requirements.txt
bash reproduce.sh
```

脚本会：删除同名旧容器 → 启动 PostgreSQL 16 → 等待就绪 → 应用 `schema.sql` → 导入 FilmDB → 导入新电影并生成合成反馈 → 回填旧片元数据 → 导入 MovieLens 真实反馈 → 运行合成实验与 MovieLens 评价 → 运行 NLQ、查询计划和画图。

如果本机没有 `postgres:16` 镜像但已有 `postgres:16-alpine`，脚本会自动回退到后者；也可以显式指定：

```bash
POSTGRES_IMAGE=postgres:16-alpine bash reproduce.sh
```

### 手动复现（等价步骤）

```bash
docker rm -f cs213p2 2>/dev/null || true
docker run --name cs213p2 -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=cs213p2 \
  -p 5433:5432 -d postgres:16
# 等待 pg_isready 后：
docker exec -i cs213p2 psql -U postgres -d cs213p2 -v ON_ERROR_STOP=1 < schema.sql

python load_filmdb.py             # FilmDB: 9,204 -> 9,202 rows
python generate_data.py           # +2,790 movies; 30 synthetic users; 504 feedback
python backfill_tmdb.py --import  # +2,027 legacy movies with genres/overview
python movielens_import.py        # 550 real users; 40,167 feedback; 1,650 test likes
python run_experiments.py         # synthetic results
python run_movielens_eval.py --eval --dataset movielens
python nlq.py --demo              # 15 NLQ examples
python eval_nlq_compare.py
python run_query_plans.py
python make_figures.py
```

单独运行某条 SQL：

```bash
docker exec -i cs213p2 psql -U postgres -d cs213p2 -v movie_id=9863 -v user_id=2 < queries.sql
```

### 重新生成报告

```bash
python fill_report.py
python build_report.py report_final_filled.md report.pdf
```

### 重新构建原始数据（可选）

`data/new_movies.csv`、`data/tmdb_backfill.csv` 和 MovieLens 文件已随项目提供，正常复现不需要联网。若要从原始数据集重建：

```bash
python build_dataset.py --refresh    # 重新下载 TMDb/Wikidata
python generate_data.py --build
python backfill_tmdb.py --build      # 重新下载 TMDb 并生成回填 CSV
```

## 4. 数据来源与规模

| 数据 | 来源 | 规模 | 说明 |
|---|---|---|---|
| 原始 FilmDB | 课程提供的 `05_数据与代码/filmdb.sql` | 9,202 部电影、29,097 人、70,018 条演职员关系 | 真实数据；合并 2 组继承重复 |
| TMDb 5000 | GitHub 公开镜像 `carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis` | 2,582 部新电影 | 真实 TMDb 元数据、简介、类型、演员/导演、评分/票数 |
| Wikidata | Wikidata Query Service（CC0） | 208 部新电影 | 191 部 2018–2025 中国/华语电影 + 17 部冯小刚作品 |
| TMDb 回填 | 被跳过的 TMDb 重复行 | 2,027 部旧片 | 只补空字段；类型/简介覆盖 2,790 → 4,817 部 |
| MovieLens | `ml-latest-small`（学术研究许可） | 610 用户 / 100,836 条评分；匹配 550 用户 / 40,167 条 ±1 反馈 | 真实反馈；留出最新 3 条正反馈，共 1,650 条 |

- 新电影 **2,790** 部；**100%** 同时具有 genres 和 description（要求 ≥80%）。
- 2018 年以来中国/华语新电影 **192** 部；所有新片有 `source` 和 `external_id`（TMDb ID / Wikidata QID），无伪造 ID。
- 电影、人物、演职员均为真实公开数据；MovieLens 用户/反馈为真实；30 个合成用户仅用于冷启动/纯负反馈演示。
- 去重：规范化标题 + 年份；`UNIQUE(source, external_id)` 保证重复导入幂等；MovieLens 匹配表见 `data/movielens_mapping.csv`。

## 5. 关键结果（实际运行）

最终结果以 `results/` 为准：

- 表行数：`movies=11,992`、`people=29,097`、`credits=70,018`、`genres=60`、`movie_genres=12,195`、`countries=189`、`users=580`、`feedback=40,671`（1,722 条留出喜欢）。
- 相似度示例：`Spirited Away` → `Howl's Moving Castle`（0.6632）、`Princess Mononoke`（0.6242）；`Shadow` → `Cliff Walkers`（0.5900）。
- MovieLens 真实反馈（550 用户、1,650 条留出喜欢）：内容过滤 HR@10=0.0436、NDCG@10=0.0093；Item-CF **0.2018 / 0.0582**；混合 0.1109 / 0.0303；热门基线 0.0527 / 0.0126。见 `results/movielens_eval.json`。
- 合成反馈对照（30 用户、72 条留出喜欢）：见 `results/eval_metrics.json`。
- NL→SQL：15 个官方示例两种方法均 15/15；24 个改写问句规则法 18/24 可解析、16/24 非空，槽位法 24/24。见 `results/nlq_compare.json`。
- 查询计划与时间见 `results/query_plans.txt` / `results/query_plans.json`；调参/消融见 `results/tuning.csv` / `results/ablation.csv`。

## 6. AI 使用披露

AI 使用、外部依赖与数据来源的详细披露见 `ai_disclosure.md`。
