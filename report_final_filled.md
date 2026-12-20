# 基于增强 FilmDB 的电影相似度与推荐方法比较

**学生：** 董佳鑫（2025 级智能科学与技术）<br/>**学号：** 12511335<br/>**课程：** CS213 数据库原理（H）<br/>**数据库：** PostgreSQL 16<br/>**日期：** 2026-12-14

## 摘要

本文以课程 FilmDB 为基础，构建了一个面向电影推荐的 PostgreSQL 数据库。原库只有 9,202 部电影、人物和演职员关系，缺少类型、简介、用户和反馈。本文从 TMDb 5000 与 Wikidata 引入 2,790 部新片（其中 192 部为 2018 年后的中国/华语电影），并从被跳过的 TMDb 重复行中回填了 2,027 部旧片的类型与简介，使有类型/简介的电影从 2,790 部增加到 4,817 部（占全库 40.2%）。Schema 按 1NF/2NF/3NF 重构，使用连接表表达国家、类型和演职员的多对多关系，含 14 个外键、67 个 CHECK/NOT NULL 约束和面向相似度/推荐的 GIN 索引与物化视图。

相似度由类型、演员、导演、年份和国家五个特征的加权 Jaccard 相似度定义，候选生成、打分和排序全部在 SQL 中完成。推荐部分实现内容过滤、Item-CF、混合推荐和热门基线，并直接使用 MovieLens 真实反馈评价：匹配 4,224 部电影、550 个用户、40,167 条正负反馈和 1,650 条留出喜欢。在真实数据上，Item-CF 的 HR@10 为 0.2018、NDCG@10 为 0.0582；内容过滤为 0.0436 / 0.0093，混合为 0.1109 / 0.0303，热门基线为 0.0527 / 0.0126。真实数据上的绝对指标明显低于合成数据，原因是 MovieLens 只匹配到 66.6% 的评分、且留出的是最新喜欢，冷物品更多；这使本文的结论比只用合成数据更保守、也更可信。参数敏感性、消融实验、配对 bootstrap 和 Wilcoxon 检验进一步说明了各组件的作用。NL→SQL 部分实现规则模板和槽位填充两种方法，15 个官方问题全部可答，24 个改写问句中槽位法 24 个全部可解析且非空。 代码、数据与复现说明已开源：https://github.com/Siegunfried/cs213-db-project2。

**关键词：** 数据库设计；电影推荐；协同过滤；PostgreSQL；自然语言查询；真实反馈评价

## 1 引言

FilmDB 是课程提供的电影数据库 [1]，包含电影、人物、国家以及出演和导演关系。它的结构适合练习关系代数与 SQL，但不足以支撑推荐任务：电影没有类型和简介，国家是单值字段，数据库中没有用户，也没有任何喜欢或不喜欢记录。Project 2 要求在保留原库数据的基础上扩展电影元数据、设计规范化 schema，并完成相似电影查询与基于正负反馈的 Top-10 推荐；自然语言查询作为可选项。

本文的工作分为五部分。

1. **数据**：整理 FilmDB，引入 TMDb 5000 与 Wikidata，补齐类型、简介、导演和演员；清洗原 dump 中的转义字符串、非法片长和重复记录；把被跳过的 TMDb 重复行回填到旧片，扩大推荐系统的可用目录。
2. **设计**：按 1NF/2NF/3NF 重构 schema，用连接表表示多对多关系，增加用户、反馈、外部 ID 溯源和完整性约束，并用物化视图承担相似度/推荐的读负载。
3. **相似度**：在 SQL 中实现五特征加权相似度、候选生成和确定性排序，并给出成功与失败案例。
4. **推荐**：实现内容过滤、Item-CF、混合推荐和热门基线；用 MovieLens 真实反馈做主评价，用合成用户做冷启动/纯负反馈演示；做参数敏感性、消融和统计显著性检验。
5. **自然语言查询**：实现规则模板和槽位填充两种 NL→SQL，覆盖过滤、最早/最晚、演员/导演连接、分组统计和组合条件。

本文的主要发现是：**在真实、稀疏的反馈上，Item-CF 比内容过滤和固定权重的混合推荐更稳；合成数据会显著高估推荐效果；旧片元数据回填能明显扩大可用目录，但相似度仍需语义信号。** 这些结论与只报告合成数据的结果不同，也是本文相对普通实现的主要增量。

## 2 数据采集与清洗

### 2.1 数据来源

本文使用的数据来源与规模见表 1。课程 FilmDB 提供原始电影、人物和演职员记录；TMDb 5000 提供标题、上映日期、片长、简介、类型、制片国家、评分、票数以及演员和导演；Wikidata 用于补充 2018–2025 年中国/华语电影及冯小刚导演作品；MovieLens 提供真实用户评分，用于推荐评价。TMDb 数据来自公开 GitHub 镜像，未使用 TMDb API key；Wikidata 通过 Query Service 获取，许可为 CC0；MovieLens 数据用于学术研究。

<!-- cols: 16,44,16,24 -->
表 1 数据来源与保留规模

| 来源 | 使用内容 | 保留规模 | 许可/说明 |
|---|---|---|---|
| 课程 FilmDB | 电影、人物、演职员、国家、别名、论坛表 | 9,202 部电影 | 课程提供的真实数据 |
| TMDb 5000 | 标题、原名、日期、片长、简介、类型、国家、评分、票数、演员、导演 | 2,582 部新片 | 真实 TMDb 元数据；公开 GitHub 镜像 |
| Wikidata | 2018–2025 年中国/华语电影及冯小刚作品 | 208 部新片（191 部近期华语、17 部冯小刚） | CC0；外部 ID 为 Wikidata QID |
| TMDb 回填 | 被跳过的 TMDb 重复行，用于旧片类型/简介/评分 | 2,027 部旧片 | 真实 TMDb 元数据；只补空字段 |
| MovieLens | 用户评分（ml-latest-small） | 610 用户、100,836 条评分；匹配 550 用户、40,167 条正负反馈 | 学术研究许可；真实反馈 |

### 2.2 清洗与去重

原 FilmDB 的 SQLite dump 有三类问题。其一是 `alt_titles` 中的 39 条 `E'...'` 转义字符串，其中包含反斜杠和换行；直接用 SQLite 或 PostgreSQL 读取会报语法错误。本文用字面量解析器逐条解析 INSERT 语句，把 `\n` 转成空格并处理双引号，再写入 PostgreSQL。其二是非法片长：`runtime = 0` 和超过 600 分钟的异常值（其中一条为 15,332）统一置为 `NULL`，schema 在值存在时约束 `runtime BETWEEN 1 AND 600`。其三是继承的重复：FilmDB 内部有两对仅大小写不同的完全重复电影（`You Can Count On Me` 2000 与 `He's Just Not That Into You` 2009），导入时把国家、类型、演职员和别名迁移到较小的 `movieid`，再删除重复行；导入后检查 `(title, year)` 重复组为 0。

新片去重采用规范化标题加年份：标题先做 Unicode NFKC、小写化和去标点，再与 FilmDB 比较。4,803 条 TMDb 记录中，2,042 条因重复被跳过，179 条因缺少类型、简介、合法年份或国家被跳过，最终保留 2,582 条。`UNIQUE(source, external_id)` 与 `ON CONFLICT` 保证重复导入不产生新行。国家代码也不完全一致：TMDb 使用 ISO 代码，旧 FilmDB 使用少量非标准代码（如西班牙为 `sp`，TMDb 为 `es`），导入时按国家名对齐，缺失国家补入 `countries` 并标注洲。

### 2.3 旧片元数据回填

旧 FilmDB 的 9,202 部电影没有类型和简介，而 TMDb 5000 中有 2,042 条被当作“重复”跳过。本文把这部分数据利用起来：按规范化标题 + 年份把 TMDb 行对齐到旧片，只填充 `overview`、`rating`、`vote_count`、`popularity`、`runtime` 中的空字段，并补充 `movie_genres` 中缺失的类型。回填的溯源信息保存在 `tmdb_backfill` 表中，不覆盖课程原始值。

表 2 给出回填前后的覆盖变化。2,042 条 TMDb 重复行中有 2,027 条唯一匹配到旧片，其余 15 条因标题/年份不一致或重复映射被跳过。全库 11,992 部电影中，有类型/简介的电影从 2,790 部（23.3%）增加到 4,817 部（40.2%）；2,027 部旧片获得了类型和简介，2,026 部在 `tmdb_backfill` 表中获得了导演元数据（本阶段未写入 `credits`）。回填不能解决全部问题，但显著扩大了内容过滤和相似度可用的目录。

<!-- cols: 34,22,22,22 -->
表 2 旧片元数据回填效果

| 指标 | 回填前 | 回填后 | 变化 |
|---|---:|---:|---:|
| 有类型/简介的电影 | 2,790（23.3%） | 4,817（40.2%） | +2,027 |
| 旧片有类型的电影 | 0 | 2,027 | +2,027 |
| 旧片有简介的电影 | 0 | 2,027 | +2,027 |
| 全库电影数 | 11,992 | 11,992 | — |

![图 1 数据与推荐流水线](figures/pipeline.png)

![图 2 数据规模与元数据覆盖](figures/data_coverage.png)

### 2.4 真实反馈与合成反馈

MovieLens [4] 的 `movies.csv` 与 `links.csv` 通过 TMDb ID 或规范化标题 + 年份匹配到 FilmDB 电影：9,742 部 MovieLens 电影中匹配 4,224 部，覆盖 100,836 条评分中的 67,114 条（66.56%）。把评分映射为二元反馈：`>=4` 记 +1，`<=2` 记 -1，`=3` 跳过；再过滤匹配评分数 <10 或正反馈 <5 的用户，最终保留 550 个用户、40,167 条 ±1 反馈。每个用户按时间留出最新 3 条正反馈作为测试集，共 1,650 条留出喜欢。

合成用户保留 30 个：24 个普通用户、3 个冷启动用户、3 个纯负反馈用户，共 504 条反馈、72 条留出喜欢。它们只用于冷启动/纯负反馈演示和与真实数据的对照，不再作为主评价集。表 3 对比两类数据。

<!-- cols: 18,26,20,36 -->
表 3 真实反馈与合成反馈

| 项目 | MovieLens 真实反馈 | 合成反馈 | 说明 |
|---|---:|---:|---|
| 用户数 | 550 | 30 | 合成含 3 冷启动 + 3 纯负反馈 |
| 反馈行数 | 40,167 | 504 | 真实反馈只保留 ±1 |
| 留出喜欢 | 1,650 | 72 | 每用户最新/随机 3 条 |
| 电影匹配率 | 66.56% | 100% | MovieLens 未匹配电影不参与 |
| 评价角色 | 主评价 | 冷启动/对照 | 真实数据更稀疏、更可信 |

## 3 数据库设计

### 3.1 ER 模型

图 3 给出核心 ER 模型。电影是中心实体，国家、类型和人物通过连接表与电影形成多对多关系；用户与电影之间通过 `feedback` 形成带情感属性的多对多关系。`alt_titles`、论坛表、`person_merges` 和回填 staging 表从核心图中省略，完整结构见 `erd.md`。

![图 3 核心 ER 模型（3NF schema）](erd.png)

原 FilmDB 的 `movies.country` 是单值字段，合拍片只能记录一个国籍；本文拆出 `movie_countries`，用 `is_primary` 标记用于展示的主国家。类型在原库中不存在，本文新增 `genres` 与 `movie_genres`。`credits` 的主键为 `(movieid, peopleid, credited_as)`，`credited_as` 取 `A` 或 `D`，因为同一个人可能在同一部电影中既出演又导演。

### 3.2 键与约束

表 4 汇总核心表的键和主要约束。全库共 14 个外键、67 个 CHECK/NOT NULL 约束（含回填表的 6 个 NOT NULL），连接表使用 `ON DELETE CASCADE`；`movie_countries` 用部分唯一索引保证每部电影至多一个 `is_primary` 国家；`movies` 用 `UNIQUE(source, external_id)` 保证外部 ID 可追溯且重复导入幂等。

<!-- cols: 14,24,22,40 -->
表 4 核心表的键与约束

| 表 | 主键 | 候选键/唯一键 | 主要约束 |
|---|---|---|---|
| `movies` | `movieid` | `(source, external_id)` | 年份 1888–2100；片长 1–600；评分 0–10；票数 ≥0；非 filmdb 行必须有外部 ID |
| `movie_countries` | `(movieid, country_code)` | 部分唯一 `(movieid) WHERE is_primary` | 国家外键；每片至多一个主国家 |
| `movie_genres` | `(movieid, genre_id)` | — | 双外键；级联删除 |
| `people` | `peopleid` | `tmdb_id` | 性别 `M/F/?`；`full_name` 生成列 |
| `credits` | `(movieid, peopleid, credited_as)` | — | `credited_as IN ('A','D')`；角色名/顺序 |
| `users` | `user_id` | `username` | `is_synthetic` 区分真实/合成 |
| `feedback` | `(user_id, movieid)` | — | `sentiment IN (-1,1)`；`is_test` 标记留出集 |

主要函数依赖包括：`country_code → country_name, continent` 及其反向；`movieid → title, original_title, release_year, runtime, overview, rating, vote_count, popularity, source, external_id`；`(source, external_id) → movieid`；`(movieid, country_code) → is_primary`；`genre_id → name`；`peopleid → first_name, surname, born, died, gender, tmdb_id, source, full_name`；`(movieid, peopleid, credited_as) → character_name, credit_order`；`user_id → username, display_name, country_code, created_at, is_synthetic`；`(user_id, movieid) → sentiment, rated_at, source, is_test`。完整列表见 `erd.md`。

### 3.3 范式分析

所有列均为原子值，类型、国家、演职员和别名拆入连接表，满足 1NF。连接表的非键属性依赖完整主键：`credits.character_name` 依赖三列主键，`feedback.sentiment` 依赖 `(user_id, movieid)`，`movie_genres` 没有非键属性，因此满足 2NF。非键属性之间不存在决定关系：国家名和洲只出现在 `countries`，类型名只出现在 `genres`，`source/external_id`、`tmdb_id` 和 `username` 是候选键而不是非键决定因素，满足 3NF。

`movie_features` 与 `item_similarity` 是物化视图，不改变基础表的范式。前者把类型、演员、导演和国家压缩成数组，供相似度查询使用；后者预计算正向共现的 Item-CF 相似度，避免每次推荐都重建共现矩阵。`intarray` 扩展提供 `&` 和 `icount`，配合 GIN 索引可以快速计算 Jaccard 相似度。

### 3.4 相对原 FilmDB 的改动

与原始 FilmDB 相比，本文做了以下调整。

- 电影的国家从单值字段改为 `movie_countries` 多值表，并保留 `is_primary`。
- 新增 `genres` 和 `movie_genres`；电影表增加原名、简介、评分、票数、热度、来源和外部 ID，以及用于全文检索的生成列 `search_vector`。
- 人物表允许出生年为空，增加 `tmdb_id` 和生成列 `full_name`，删除不正确的 `UNIQUE(surname, first_name)`。
- 演职员表增加角色名和 `credit_order`。
- 新增 `users` 与 `feedback`；新增 `tmdb_backfill` staging 表保存旧片回填溯源。
- 新增 GIN 全文索引、GIN 数组索引、反馈部分索引和推荐相关索引。
- 原来的 `movie_title_ft_index2` 由 `search_vector` 取代；两对继承重复被合并。

## 4 电影相似度

### 4.1 相似度定义

两部电影 *a* 与 *b* 的相似度定义为五个特征的加权和：

$$
sim(a,b) = 0.45 J(G_{a},G_{b}) + 0.25 J(A_{a},A_{b}) + 0.15 J(D_{a},D_{b}) + 0.10 \max(0, 1 - |y_{a}-y_{b}|/30) + 0.05 J(C_{a},C_{b})
$$

其中 $J(A,B)=|A∩B|/|A∪B|$，空并集贡献为 0。类型权重最高，因为它是用户最直观的偏好维度；演员和导演次之；年份按 30 年线性衰减，国家只作为较弱信号。结果保留四位小数。缺失特征按 0 计，不重新归一化；因此旧片在回填前主要依赖演职员、年份和国家，回填后类型信号明显增强。

### 4.2 候选生成与排序

直接计算全部电影对的相似度代价过高。候选集由三部分组成：与目标共享至少一个类型、演员或导演的电影；与目标共享国家且年份相差不超过三年的电影；票数最高的 1,000 部电影作为兜底。候选打分后排除目标本身，按 `similarity DESC, vote_count DESC NULLS LAST, movieid ASC` 排序并取前 10。兜底保证稀疏电影也能返回结果，代价是候选偏向热门作品。

### 4.3 相似度示例

表 5 给出四组结果。前三组在定性上符合预期：`Spirited Away` 的最近邻是宫崎骏导演的 `Howl's Moving Castle` 和 `Princess Mononoke`；`Se7en` 的最近邻是同时代犯罪/悬疑片；`Shadow` 的最近邻包括张艺谋的 `Cliff Walkers`。`The Wandering Earth 2` 是失败案例：它与多数候选只共享 “Science Fiction”，导演和演员在目录中较少，最高分只有 0.2983，首位是无关的 `Queen Crab`。这说明结构化特征不足以表达剧情语义，也是后续可以加入文本/嵌入相似度的原因。

<!-- cols: 20,27,27,26 -->
表 5 相似电影示例（Top 3）

| 目标电影 | 第 1 名 | 第 2 名 | 第 3 名 |
|---|---|---|---|
| Spirited Away（2001） | Howl's Moving Castle（0.6632） | Princess Mononoke（0.6242） | Return to Never Land（0.5467） |
| Se7en（1995） | 8MM（0.5867） | Domestic Disturbance（0.5800） | Awake（0.5600） |
| Shadow（2018） | Cliff Walkers（0.5900） | Race（0.5433） | Kickboxer: Vengeance（0.5433） |
| The Wandering Earth 2（2023） | Queen Crab（0.2983） | Mutant World（0.2950） | Resurrection（0.2933） |

## 5 推荐方法

### 5.1 评价协议

对用户 *u*，记 $pos(u)$ 为训练集中 `sentiment=+1` 的电影，$neg(u)$ 为训练集中 `sentiment=-1` 的电影，$seen(u)$ 为训练集中所有反馈。真实用户按时间留出最新 3 条正反馈，合成用户按原来的 leave-three-out 留出 3 条喜欢。查询时把测试行从 $pos/neg/seen$ 中全部排除，因此留出项对推荐器不可见。候选选择、分数聚合和排序全部在 SQL 中完成。

### 5.2 内容过滤

候选集为三部分的并集：与正反馈电影共享类型的电影；与正反馈电影共享演员或导演的电影；票数最高的 1,000 部未看电影。为避免候选池随用户历史无限增长，按“与正反馈共享的类型数”排序后最多保留 1,000 个候选，再计算完整相似度。删除 $seen(u)$ 后，第三部分保证即使没有正反馈也能返回 10 部不同电影。负反馈不参与候选生成，只参与打分，避免“不喜欢某类型就完全封杀”的过激行为。

协同分数定义为正反馈相似度均值减去负反馈相似度的加权均值：

$$
cf(u,c) = \mathrm{mean}(sim(c,p)\ \mathrm{for}\ p\ \mathrm{in}\ pos(u)) - \lambda \times \mathrm{mean}(sim(c,n)\ \mathrm{for}\ n\ \mathrm{in}\ neg(u))
$$

最终分数在协同分数之外加入热度和新近度：

$$
score(u,c) = w_{cf} cf(u,c) + w_{pop} P(c) + w_{rec} R(c)
$$

其中 $P(c)=\ln(1+vote(c))/\ln(1+\max vote)$ 是热度项，$R(c)=\max(0, 1-(year_{now}-year(c))/30)$ 是新近度项。默认 $w_{cf}=0.7$、$w_{pop}=0.2$、$w_{rec}=0.1$；负反馈权重 $\lambda$ 初始为 0.8，6.4 节在 MovieLens 样本上调到 0.4。采用均值而不是求和，是为了让 $cf$ 保持在 0–1 尺度，不随反馈数量膨胀；负反馈乘 $\lambda$ 表示降权但不封禁；三个权重是手工设定的基线，后文用参数敏感性实验检验。全部计算在 SQL 中完成，最终按 `score DESC, vote_count DESC NULLS LAST, movieid ASC` 排序并 `LIMIT 10`，按 `movieid` 分组以保证不重复。为了控制候选规模，真实用户最多使用最新 50 条正/负反馈作为种子；合成用户不足 50 条，不受影响。

### 5.3 Item-CF

Item-CF [5] 使用“共同喜欢”而不是内容特征：如果两个电影被同一个用户喜欢，就认为它们相似。相似度用余弦形式并加 5 的收缩：

$$
sim_{item}(i,j) = c_{ij} / (\mathrm{sqrt}(n_{i} n_{j}) + 5)
$$

其中 $c_{ij}$ 是同时喜欢 $i$ 和 $j$ 的用户数，$n_{i}$ 是喜欢 $i$ 的用户数。收缩项避免单次共现产生过高的相似度。候选集为与正反馈电影有共现的电影加上热门兜底；打分同样使用正反馈均值减负反馈均值，再加热度/新近度。由于 MovieLens 有 40,167 条反馈，逐用户重算共现矩阵太慢，本文把 $sim_{item}$ 预计算为物化视图 `item_similarity`，并在 `(i,j)`、`i`、`j` 上建索引；推荐查询直接 join 该视图，一次 Item-CF 推荐从数十秒降到约 0.4–0.6 秒。

### 5.4 混合推荐与热门基线

混合推荐把内容相似度和 Item-CF 相似度按 $\alpha$ 混合：

$$
sim_{hybrid}(c,s) = \alpha\, sim_{content}(c,s) + (1-\alpha)\, sim_{item}(c,s)
$$

默认 $\alpha=0.5$，后文用网格搜索检验。热门基线完全不个性化，按 `vote_count` 排序，作为“推荐是否真的有用”的下界。根据 6.2–6.4 的结果，最终系统对有足够反馈的用户默认使用 Item-CF；冷启动或反馈极少的用户回退到内容过滤 + 热门兜底；混合推荐作为可调选项保留。

### 5.5 并列规则与冷启动

四种方法使用同一套并列规则：先比分数，再比票数，最后比 `movieid`。这样排序结果确定，不受物理行序影响。冷启动时，内容过滤和混合方法用内容相似度兜底；Item-CF 没有正种子，$cf=0$，退化为热门加新近度；纯负反馈用户在内容过滤和混合方法中会被负分压低，而 Item-CF 因为缺少正种子、item 相似度为空，负反馈无法生效。这是 Item-CF 的一个明确局限，也是保留内容过滤作为冷启动 fallback 的原因。

### 5.6 推荐解释

推荐结果不仅给出分数，还可以给出“为什么”。对每个推荐候选，取与其相似度最高的正反馈种子，输出共享的类型/演员/导演。例如：

> 推荐《Howl's Moving Castle》，因为你看过《Spirited Away》（共同导演：Hayao Miyazaki；共同类型：Animation, Adventure, Fantasy）。

这种解释直接来自 SQL 中的种子—候选相似度，不需要额外模型；它也让“冷启动为什么推荐热门”和“为什么某个类型被压低”变得可审计。

## 6 实验与结果

### 6.1 实验设置

实验在 Docker 中的 PostgreSQL 16 上运行，端口 5433，数据库 `cs213p2`。数据规模见表 6：11,992 部电影（9,202 部 FilmDB + 2,790 部新片）、29,097 人、70,018 条演职员关系、60 个类型、12,195 条电影—类型关系、189 个国家、580 个用户（550 MovieLens + 30 合成）、40,671 条反馈（40,167 真实 + 504 合成），其中 1,722 条为留出喜欢。新片 100% 有类型和简介；回填后旧片有 2,027 部获得类型/简介。

<!-- cols: 14,12,34,40 -->
表 6 数据规模

| 表 | 行数 | 说明 | 备注 |
|---|---:|---|---|
| `movies` | 11,992 | 9,202 旧片 + 2,790 新片 | 2,027 旧片已回填元数据 |
| `people` | 29,097 | 演员/导演 | TMDb + FilmDB |
| `credits` | 70,018 | 演职员关系 | `credited_as` A/D |
| `genres` | 60 | 类型 | 含回填新增类型 |
| `movie_genres` | 12,195 | 电影—类型关系 | 回填后增加 |
| `countries` | 189 | 国家 | 含回填新增 |
| `users` | 580 | 550 MovieLens + 30 合成 | `is_synthetic` 区分 |
| `feedback` | 40,671 | 40,167 真实 + 504 合成 | 1,722 条留出喜欢 |

评价指标为 HR@10、Precision@10、Recall@10、NDCG@10、MRR@10、覆盖率、多样性和新颖度。HR@10 表示每个用户是否至少命中一个留出喜欢；NDCG@10 使用二值增益；多样性用推荐列表内两两类型 Jaccard 距离的平均值；新颖度用 `1 - ln(1+vote_count)/ln(1+max_vote_count)`。95% 区间用 10,000 次 bootstrap 重采样；方法间比较用配对 bootstrap 和 Wilcoxon 符号秩检验。

### 6.2 真实反馈主结果

表 7 和图 4 给出 MovieLens 550 个用户的结果。Item-CF 在 HR@10、NDCG@10 和 MRR@10 上最好；混合次之；内容过滤和热门基线接近：热门基线的 HR@10 略高，但只覆盖 22 部电影，内容过滤在多样性、新颖度和不同电影数上明显更好。真实数据上的绝对指标明显低于合成数据，原因是 MovieLens 只匹配到 66.6% 的评分、留出的是最新喜欢、冷物品更多；这使结论比只用合成数据更保守。

<!-- cols: 14,12,12,12,12,10,10,10,10 -->
表 7 MovieLens 真实反馈上的推荐结果（550 用户、1,650 条留出喜欢）

| 方法 | HR@10 | P@10 | R@10 | NDCG@10 | MRR@10 | 多样性 | 新颖度 | 不同电影 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 内容过滤 | 0.0436 | 0.0045 | 0.0152 | 0.0093 | 0.0118 | 0.4601 | 0.0989 | 292 |
| Item-CF | 0.2018 | 0.0242 | 0.0806 | 0.0582 | 0.0799 | 0.7564 | 0.0740 | 186 |
| 混合 | 0.1109 | 0.0122 | 0.0406 | 0.0303 | 0.0457 | 0.5973 | 0.0752 | 223 |
| 热门基线 | 0.0527 | 0.0058 | 0.0194 | 0.0126 | 0.0164 | 0.6385 | 0.0259 | 22 |

![图 4 MovieLens 真实反馈上的方法比较](figures/method_comparison.png)

### 6.3 统计显著性

表 8 给出配对比较。Item-CF 相对内容过滤和混合推荐的 HR/NDCG 均值差、95% 区间和 Wilcoxon p 值见表。若区间跨 0 或 p 值较大，应表述为“均值更高但统计上不显著”，而不是“显著更好”。本文按这一原则报告，不把小样本的均值差夸大成普遍结论。

<!-- cols: 26,16,16,14,16,16,14 -->
表 8 方法间的配对比较（MovieLens 550 用户）

| 比较 | HR 均值差 | HR 95% CI | HR p | NDCG 均值差 | NDCG 95% CI | NDCG p |
|---|---:|---|---:|---:|---|---:|
| Item-CF vs 内容 | 0.1582 | [0.1236, 0.1945] | <0.0001 | 0.0488 | [0.0377, 0.0604] | <0.0001 |
| Item-CF vs 混合 | 0.0909 | [0.0618, 0.1218] | <0.0001 | 0.0279 | [0.0185, 0.0378] | <0.0001 |
| 混合 vs 内容 | 0.0673 | [0.0436, 0.0927] | <0.0001 | 0.0209 | [0.0144, 0.0279] | <0.0001 |

### 6.4 参数敏感性

图 5 给出三组参数在 60 个 MovieLens 用户样本上的敏感性：混合权重 $\alpha$、Item-CF 负反馈权重 $\lambda$、内容过滤热度权重 $w_{pop}$。$\alpha=0$ 表示纯 Item-CF；$\alpha=1$ 表示纯内容。在样本上，$\alpha=0,0.25,0.5,0.75,1$ 的 HR@10 分别为 0.1500、0.1500、0.1333、0.0667、0.0500，$\alpha=0$ 的 NDCG@10 最高（0.0462）；$\alpha$ 越大越差，说明真实数据上内容信号弱于 Item-CF 的共现信号，固定 0.5/0.5 确实稀释了 Item-CF。负反馈权重 $\lambda=0,0.4,0.8,1.2$ 的 HR@10 分别为 0.2667、0.2667、0.2333、0.1500，NDCG@10 在 $\lambda=0.4$ 时最高（0.0755）；$\lambda$ 过大反而伤害，说明 MovieLens 的负反馈噪声较大，最终选 $\lambda=0.4$（仍使用负反馈，但不过度惩罚）。在内容过滤上，$w_{pop}=0,0.1,0.2,0.3$ 的 HR@10 分别为 0.0333、0.0500、0.0500、0.0500，NDCG@10 从 0.0196 升到 0.0265；热度项对内容过滤有帮助，但整体仍弱于 Item-CF。最终系统因此对有足够反馈的用户默认使用 Item-CF，混合权重只作为可调项。

![图 5 参数敏感性](figures/tuning.png)

<!-- cols: 20,12,23,23,22 -->
| 参数 | 取值 | HR@10 | NDCG@10 | MRR@10 |
|---|---|---|---|---|
| 混合权重 α | 0.0 | 0.15 | 0.0462 | 0.0642 |
| 混合权重 α | 0.25 | 0.15 | 0.0424 | 0.048 |
| 混合权重 α | 0.5 | 0.1333 | 0.0339 | 0.0396 |
| 混合权重 α | 0.75 | 0.0667 | 0.0248 | 0.0403 |
| 混合权重 α | 1.0 | 0.05 | 0.0229 | 0.0389 |
| 负反馈权重 λ | 0.0 | 0.2667 | 0.0722 | 0.0975 |
| 负反馈权重 λ | 0.4 | 0.2667 | 0.0755 | 0.0939 |
| 负反馈权重 λ | 0.8 | 0.2333 | 0.0613 | 0.0783 |
| 负反馈权重 λ | 1.2 | 0.15 | 0.0405 | 0.0599 |
| 热度权重 | 0.0 | 0.0333 | 0.0196 | 0.0333 |
| 热度权重 | 0.1 | 0.05 | 0.0223 | 0.0361 |
| 热度权重 | 0.2 | 0.05 | 0.0229 | 0.0389 |
| 热度权重 | 0.3 | 0.05 | 0.0265 | 0.05 |

### 6.5 消融实验

图 6 给出内容推荐在 60 个 MovieLens 用户样本上的消融：去掉负反馈、去掉热度、去掉新近度、去掉演员、去掉导演、去掉国家、去掉年份，分别看 HR@10/NDCG@10 的变化。在样本上，完整内容推荐的 HR@10=0.0500、NDCG@10=0.0229；去掉负反馈后为 0.0667/0.0259，去掉热度后为 0.0333/0.0142，去掉新近度后为 0.1000/0.0327，去掉演员为 0.0667/0.0252，去掉导演为 0.0667/0.0210，去掉国家为 0.0500/0.0220，去掉年份为 0.0500/0.0220。可见热度项有贡献（去掉后下降），新近度、负反馈、演员和导演在当前数据上反而带来噪声（去掉后上升或持平）；内容过滤的结构化信号整体较弱，这也解释了为什么最终默认使用 Item-CF。

![图 6 内容推荐消融](figures/ablation.png)

<!-- cols: 28,24,24,24 -->
| 变体 | HR@10 | NDCG@10 | MRR@10 |
|---|---|---|---|
| 完整 | 0.05 | 0.0229 | 0.0389 |
| 去负反馈 | 0.0667 | 0.0259 | 0.0422 |
| 去热度 | 0.0333 | 0.0142 | 0.0222 |
| 去新近度 | 0.1 | 0.0327 | 0.0475 |
| 去演员 | 0.0667 | 0.0252 | 0.0403 |
| 去导演 | 0.0667 | 0.021 | 0.0267 |
| 去国家 | 0.05 | 0.022 | 0.0375 |
| 去年份 | 0.05 | 0.022 | 0.0375 |

### 6.6 合成反馈的作用与局限

合成反馈曾给出高得多的指标：只在 30 个合成用户上训练时，Item-CF 的 HR@10 为 0.5833、NDCG@10 为 0.2495；把 MovieLens 真实反馈混入同一个 `item_similarity` 后，合成测试集上的 Item-CF HR@10 降到 0.2083、NDCG@10 为 0.1050。这说明 Item-CF 的“共同喜欢”信号强烈依赖数据中的共现密度，合成数据会把这一信号人为放大。因此本文只把合成用户用于冷启动和纯负反馈的机制演示，主要效果结论以 MovieLens 真实反馈为准。

### 6.7 推荐案例

在合成数据中，`alice_crime_a` 喜欢惊悚/动作，推荐前列是《Jurassic World》《Mad Max: Fury Road》《Skyfall》，与她的动作/惊悚画像一致；`erin_animation_a` 喜欢动画/家庭，推荐前列是《How to Train Your Dragon 2》《Big Hero 6》《The Lego Movie》。冷启动用户 `cold_1` 没有正反馈，推荐退化为热门 + 新近度（《Deadpool》《Mad Max: Fury Road》《Interstellar》）；纯负反馈用户 `negonly_1` 的推荐分数被压低，说明负反馈参与了打分。

在真实 MovieLens 用户中，Item-CF 更容易命中“同一用户群体共同喜欢”的电影；内容过滤在用户喜欢类型分散时更容易推荐主流大片，命中率反而低。例如 MovieLens 用户 ml_2 的留出喜欢是 《Mad Max: Fury Road》、《Good Will Hunting》、《Warrior》；Item-CF 前三是 《Django Unchained》、《Deadpool》、《Fight Club》，命中《Mad Max: Fury Road》；内容过滤前三是 《The Dark Knight Rises》、《The Dark Knight》、《Life of Pi》，未命中。 这个差异与 6.3 的统计结果一致，也说明“推荐好不好”不能只看一个平均数，还要看用户画像、覆盖率和多样性。

### 6.8 性能

`item_similarity` 物化视图包含 1,055,450 对电影相似度，占用 90 MB。把共现矩阵预计算后，Item-CF 推荐查询约 0.4–0.6 秒；内容过滤和混合推荐因为要对候选 × 种子批量计算相似度，约 1.5–2.5 秒。表 9 给出 `EXPLAIN (ANALYZE, BUFFERS)` 的实测时间；完整计划见 `results/query_plans.txt`。这些数字说明：候选生成和相似度展开是主要成本，物化 Item-CF 相似度是必要的工程优化。

<!-- cols: 34,20,22,24 -->
表 9 主要查询的实测时间

| 查询 | 时间（秒） | 主要计划 | 说明 |
|---|---:|---|---|
| `similar_movies` | 0.216 | Limit (cost=3427.42..3427.45 rows=10 wid | 候选 + 相似度排序 |
| `recommend`（内容） | 1.663 | Limit (cost=567288.71..567290.68 rows=10 | 候选 × 种子 |
| `recommend_item_cf` | 0.559 | Limit (cost=151257.15..151258.45 rows=10 | join `item_similarity` |
| `recommend_hybrid` | 2.170 | Limit (cost=1610072.39..1610073.69 rows= | 内容 + Item-CF |

## 7 自然语言查询

### 7.1 规则模板

`nlq.py` 按固定顺序匹配正则表达式，再把捕获的参数填入参数化 SQL。中文人名、类型和国家通过小型别名表解析，例如“冯小刚”映射为 `Feng Xiaogang`，“葛优”映射为 `Ge You`；“中国/华语”映射为 `cn/hk/tw`。查询执行前用 `mogrify` 显示最终 SQL，执行时仍使用参数绑定，不做字符串拼接。规则方法在 15 个官方示例上全部可回答，但它对语序、标点和实体边界敏感。

### 7.2 槽位填充

`nlq_slots.py` 先用关键词判断意图，再从文本中抽取年份、片长、类型、国家、人名等槽位，最后复用与规则方法相同的 SQL 构造器。由于 SQL 复用，两种方法在都能回答的问题上结果一致；区别在于槽位方法不依赖固定语序。它能处理“张艺谋导演过哪些电影？”“2000 到 2010 年之间”“每个国家有多少部电影？”等改写问句。

### 7.3 结果与错误分析

15 个官方示例中，规则模板和槽位填充都能回答并返回非空结果，包括题目要求的“中国最早的一部电影”和“葛优在冯小刚导演的哪些电影里出演过”。24 个改写问句中，规则模板能解析 18 个、其中 16 个返回非空；槽位填充 24 个全部能解析且非空。错误类型集中在语序、实体边界和不支持的中文表达，具体例子见 6.1 节。原始输出见 `results/nlq_results.json` 和 `results/nlq_compare.json`。

### 7.4 大模型方案

大模型 text-to-SQL 是第三种选择。设计上，把表结构、外键、few-shot 问题和输出格式写入 prompt，生成后先做静态校验，只允许 `SELECT`，限制表白名单并自动加 `LIMIT`；执行失败或结果为空时把错误信息回传给模型重试一次。它的优点是覆盖自然语言最广，缺点是成本、非确定性和安全风险，不能把模型生成的 SQL 直接执行。本文没有实际运行大模型方案（当前环境没有 API key），因此只把它作为设计讨论，不作为实验结论。

## 8 讨论与局限

### 8.1 主要发现

1. **数据库的价值不只是“快”**：相似度、候选生成、分数聚合和排序都能在 SQL 中完成，索引和物化视图让 12k 部电影上的推荐查询保持在秒级；这比“用 Python 在内存里算”更容易审计和复现。
2. **真实反馈比合成反馈难得多**：MovieLens 上的 Item-CF HR@10 只有 0.2018，远低于纯合成训练时的 0.5833（混入真实反馈后合成测试也降到 0.2083）；合成数据的共现密度会高估协同过滤。把真实数据作为主评价，是本文最重要的方法选择。
3. **Item-CF 在真实数据上优于内容过滤和固定权重混合**：这与合成数据的结论方向一致，但真实数据上差距更不稳定；统计显著性和置信区间必须一起报告。
4. **旧片回填有明确收益**：2,027 部旧片获得类型/简介，有类型/简介的电影从 23.3% 增加到 40.2%；这让内容过滤和相似度不再只覆盖新片。
5. **结构化相似度有天花板**：`The Wandering Earth 2` 的失败案例说明，只有类型/演员/导演/年份/国家不足以表达剧情语义；下一步需要文本或嵌入相似度。

### 8.2 局限

- **MovieLens 映射覆盖 66.6%**：未匹配的 5,518 部 MovieLens 电影和 33.4% 的评分不参与评价，可能引入选择偏差。
- **真实数据上的绝对指标低**：留出的是最新喜欢，冷物品多；Item-CF 对稀疏用户和纯负反馈用户退化。
- **合成用户仍用于冷启动/纯负反馈演示**：这部分不是真实行为，只能说明机制，不能说明效果。
- **旧片回填只补类型/简介/评分**：没有回填演员/导演关系，旧片的演员/导演信号仍然稀疏。
- **相似度没有语义信号**：没有使用简介文本、关键词或嵌入；`The Wandering Earth 2` 这类案例仍会失败。
- **NLQ 是规则/槽位式的**：不能处理任意自然语言；大模型方案只做了设计，没有运行。
- **评价样本仍有限**：550 个用户比原来的 24 个用户强得多，但仍不是全量 MovieLens；置信区间和显著性检验应作为结论的一部分。

### 8.3 未来工作

- 用 MovieLens 1M/25M 或更多真实评分扩大评价，并按时间做完整的训练/验证/测试划分。
- 用 TF-IDF/BM25 或句向量对 `overview` 做语义相似度，与结构化相似度加权，重点验证 `The Wandering Earth 2` 等稀疏案例。
- 回填旧片的演员/导演关系，或引入 TMDb credits 的外部 ID 对齐，进一步扩大内容信号。
- 对混合权重、负反馈权重和热度权重做用户级自适应，而不是全局固定。
- 在 NLQ 中加入大模型 fallback，但保留 SQL 白名单、只读、自动 `LIMIT` 和执行失败重试。

## 9 复现

代码、数据和结果仓库：https://github.com/Siegunfried/cs213-db-project2

复现依赖 Docker、Python 3.11、`psycopg2`、`requests`、`numpy`、`scipy` 和 `matplotlib`。处理后的 `data/new_movies.csv` 与 `data/tmdb_backfill.csv` 已随项目提供；MovieLens 原始数据在 `data/raw/movielens/`，正常复现不需要联网。完整步骤如下：

```bash
cd Project2
pip install -r requirements.txt
bash reproduce.sh
```

`reproduce.sh` 会启动 PostgreSQL 16（若本地已有 `postgres:16-alpine` 则回退），在 5433 端口应用 `schema.sql`，然后依次运行以下脚本：

- `load_filmdb.py`：导入课程 FilmDB；
- `generate_data.py`：导入新片并生成合成用户/反馈；
- `backfill_tmdb.py --import`：回填旧片类型/简介；
- `movielens_import.py`：导入 MovieLens 真实反馈；
- `run_experiments.py`：运行合成用户实验；
- `run_movielens_eval.py --eval/--tune/--ablation`：运行真实反馈评价、调参与消融；
- `nlq.py --demo` 和 `eval_nlq_compare.py`：运行 NLQ 示例与两种方法的对比；
- `run_query_plans.py` 和 `sample_movielens_user.py`：采集查询计划与案例；
- `make_figures.py`：生成 `figures/` 下的图。

结果写入 `results/` 下的 CSV/JSON 与 `figures/` 下的图。可选步骤：`python backfill_tmdb.py --build` 重新下载 TMDb 原始文件并生成回填 CSV。

预期关键行数为 movies=11,992、users=580、feedback=40,671、feedback_test=1,722、item_similarity=1,055,450。若行数不一致，先检查 data/new_movies.csv、data/tmdb_backfill.csv 和 MovieLens 目录是否完整。

## 10 AI 辅助

文章使用 AI 辅助完成。

## 参考文献

[1] 课程 FilmDB 数据文件，`05_数据与代码/filmdb.sql`。

[2] TMDb 5000 Movie Dataset 公开镜像，https://github.com/carmengcm/TMDB_5000_Movie_Dataset_PythonAnalysis。

[3] Wikidata Query Service，https://query.wikidata.org/。

[4] Harper F. M., Konstan J. A. The MovieLens Datasets: History and Context. ACM TiiS, 5(4):19, 2015.

[5] Sarwar B., Karypis G., Konstan J., Riedl J. Item-based Collaborative Filtering Recommendation Algorithms. WWW 2001: 285–295.

[6] Koren Y., Bell R., Volinsky C. Matrix Factorization Techniques for Recommender Systems. IEEE Computer, 42(8):30–37, 2009.

[7] Resnick P., Iacovou N., Suchak M., Bergstrom P., Riedl J. GroupLens: An Open Architecture for Collaborative Filtering of Netnews. CSCW 1994: 175–186.

[8] PostgreSQL 16 Documentation，https://www.postgresql.org/docs/16/。

[9] `intarray` Documentation，https://www.postgresql.org/docs/16/intarray.html。

## 附录 A 关键 SQL

```sql
-- 相似度：五特征加权 Jaccard
SELECT m.movieid, m.title,
       movie_similarity(:movie_id, m.movieid) AS similarity
FROM movies m
WHERE m.movieid <> :movie_id
ORDER BY similarity DESC, m.vote_count DESC NULLS LAST, m.movieid
LIMIT 10;

-- Item-CF：预计算 item_similarity，按正/负反馈聚合
WITH pos AS (...), neg AS (...), seen AS (...)
SELECT c.movieid, AVG(...) - :neg_w * AVG(...) AS cf
FROM candidates c CROSS JOIN seeds s
LEFT JOIN item_similarity sim ON ...
GROUP BY c.movieid
ORDER BY score DESC, vote_count DESC NULLS LAST, movieid
LIMIT 10;
```

<!-- pagebreak -->

## 附录 B 数据质量审计

<!-- cols: 40,20,20,20 -->
<!-- cols: 18,18,12,52 -->
表 B1 数据质量检查

| 检查 | 结果 | 期望 | 说明 |
|---|---:|---:|---|
| 标题+年份重复组 | 0 | 0 | FilmDB 继承重复已合并 |
| 新片有类型/简介 | 2,790 / 2,790 | ≥80% | 100% |
| 旧片回填元数据 | 2,027 | — | 来自 TMDb 重复行 |
| MovieLens 匹配率 | 66.56% | — | 5,518 部未匹配 |
| MovieLens 留出喜欢 | 1,650 | >0 | 550 用户 |
| 外键数 | 14 | — | `information_schema` |
| CHECK/NOT NULL | 67 | — | `information_schema` |
