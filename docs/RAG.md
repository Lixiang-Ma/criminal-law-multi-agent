# 检索管线设计与调参手册

> 目标读者：需要理解 / 调优检索质量的开发者。
> 覆盖范围：`app/rag/`（召回、融合、重排、上下文补全）+ `app/graph/rewrite.py`（多轮改写）。
> 所有开关与阈值集中在 `config.py`，支持一键启停与 A/B，不改代码。

---

## 1. 全链路总览

```
用户 query (+ chat_history)
   │
   ├─[① 多轮改写] rewrite.rewrite_query() → 脱离上下文也能独立理解的检索 query
   │
   ▼
hybrid_search()
   ├─ 向量召回 (Chroma, cosine) ─┐
   │                              ├─[② RRF 加权融合]→ 前 RERANK_CANDIDATES 条候选
   ├─ BM25 稀疏召回 ──────────────┘                          │
   │                                                         ▼
   │                                    [③ 交叉编码器重排 + 得分过滤]
   │                                                         │
   │                                                         ▼
   │                                                    TOP_K 条文
   │                                                         │
   └───────────────────────[④ 上下文补全] 附编/章/节说明 + 相邻法条
                                                             │
                                                             ▼
                                        retrieved_articles → 研判 / 文书 / 校验
```

| # | 环节 | 解决的问题 | 模块 | 主要开关 |
|---|---|---|---|---|
| ① | 多轮查询改写 | 追问省略主语 → 召回漂移 | `app/graph/rewrite.py` | `USE_QUERY_REWRITE` |
| ② | 混合检索 + RRF 融合 | 单通道召回不足；向量与 BM25 量纲不同难加权 | `app/rag/{bm25,fusion,retriever}.py` | `USE_HYBRID` / `RRF_*` |
| ③ | 重排 + 得分过滤 | 低分噪声条文污染大模型输入 | `app/rag/reranker.py` | `USE_RERANK` / `RERANK_MIN_SCORE` |
| ④ | 法条上下文补全 | 孤立条文缺体系视野，易误判此罪彼罪 | `app/rag/context.py` | `USE_CONTEXT_COMPLETION` |

---

## 2. 多轮查询改写

多轮对话中用户常说半截话（"那单位犯此罪怎么罚？"）。直接送检索必然漂移——检索器只认字面。
本模块在**检索规划之前**把追问改写成可独立理解的 query。

**触发条件（全满足才改写，否则零开销原样返回）**：非重试轮次 · 非精确条号路径 · 存在 `chat_history` · `USE_QUERY_REWRITE=True`。

改写提示词（`prompts.REWRITE_SYSTEM`）六条硬规则：指代消解 / 省略补全 / 术语归一（"偷东西"→"盗窃公私财物"）/ 要素保全（行为·主体·后果·情节一个不丢）/ ≤80 字 / 已自包含则沿用原文。输出严格 JSON。

**接入方式**：改写结果**整体替换**规划阶段看到的 `user_query`；检索规划器接收 `rewritten_query_override`，**不再二次改写**，避免重复 LLM 调用与漂移。改写失败降级沿用原文 + 记 warning，链路不中断。

---

## 3. 混合检索与 RRF 融合

### 3.1 BM25 稀疏召回（纯 Python，零额外依赖）

- `app/rag/bm25.py`：有 `jieba` 时用语义分词，缺失自动降级为「字符 unigram + bigram」。
- 语料与向量库**共享同一份** 507 条分片（`store.get_chunks()`），保证两路召回的文档空间完全一致。
- 参数：`BM25_K1=1.5`（词频饱和度）、`BM25_B=0.75`（长度归一），经典取值。
- `allowed_indices(filters)` 在 BM25 侧计算与向量侧 `where` 等价的允许下标集，保证两路在同一子集上打分。

### 3.2 RRF 融合公式

RRF（Reciprocal Rank Fusion）**只用排名不用原始分数**，从根本上规避 cosine 与 BM25「量纲不同、无法归一化」的难题：

```
score(d) = Σ_channels  w_ch / (RRF_K + rank_d_in_channel)
```

- `RRF_K=60`：平滑常数，越大越抹平名次差异。
- `w_ch`：通道权重，默认等权。法律术语词面重合度高时可调高 `RRF_BM25_WEIGHT` 偏置 BM25。

### 3.3 降级链（透明、可追溯）

RRF 失败 → 单通道；BM25 失败 → 纯向量；向量失败 → 纯 BM25；结果不足 → 放宽兜底。
**每次降级都写入 `degraded` 列表**供审计，工具永不因单点失败而不可用。

---

## 4. 重排与得分过滤

- 模型 `bge-reranker-v2-m3`（交叉编码器，约 2.2GB），**懒加载**，失败置 `_load_failed` 避免反复尝试。
- **分工**：向量/BM25 负责召回（507 条里捞 15~20 候选，追 Recall）；reranker 负责精排（query+doc 交叉注意力，追 Precision），算力大只用于少量候选。
- **候选宽度** `RERANK_CANDIDATES=15`（> TOP_K，给精排留余量）。
- **得分过滤**：rerank 后按 `RERANK_MIN_SCORE` 淘汰低分候选，提升送入大模型的内容纯度。
  - 经验区间 `0.05~0.15`；`0.0` = 不过滤，仅截断到 TOP_K。
  - **全部被过滤时回退原序**——零召回比少量低分更危险。
- **降级**：重排不可用时自动用 RRF 融合序（`degraded: rerank_unavailable_fallback_rrf`）。

---

## 5. 法条上下文补全

刑法是体系化法典，一条文的定性常依赖其**体系位置**与**相邻条文**。开启后每条召回法条附加：

- `context.chapter`：`{book, chapter, section, hierarchy_path}`，告诉模型这条调整的是哪类社会关系；
- `context.prev` / `context.next`：前后各 `CONTEXT_NEIGHBORS` 条，是判断「此罪与彼罪」的关键背景。

**关键约束——只附加、不改写**：主条文 `text` 原样保留，下游引用核验（真实性 / 引文一致性）仍对原文逐字比对，不受上下文影响。相邻条文截断 `CONTEXT_SNIPPET_CHARS=200`，避免稀释主条文。

---

## 6. 配置开关总表（`config.py`）

| 配置项 | 默认 | 作用 |
|---|---|---|
| `TOP_K` | 5 | 最终返回法条数 |
| `USE_HYBRID` | True | 启用向量 + BM25 混合召回 |
| `FUSION_CANDIDATES` | 20 | 每通道召回候选数 |
| `RRF_K` | 60 | RRF 平滑常数 |
| `RRF_VEC_WEIGHT` / `RRF_BM25_WEIGHT` | 1.0 / 1.0 | 两通道融合权重 |
| `USE_RERANK` | True | 启用交叉编码器精排 |
| `RERANKER_MODEL` | `models/bge-reranker-v2-m3` | 精排模型路径（相对，经 `resolve_path`） |
| `RERANK_CANDIDATES` | 15 | 送精排候选数 |
| `RERANK_MIN_SCORE` | 0.05 | 精排后得分过滤阈值 |
| `RETRIEVAL_MIN_SCORE` | — | 检索置信闸门线，低于则触发重试环 / 拒答 |
| `USE_QUERY_REWRITE` | True | 多轮改写总开关 |
| `QUERY_REWRITE_TEMPERATURE` / `_MAX_TOKENS` | 0.0 / 300 | 改写确定性与输出上限 |
| `USE_CONTEXT_COMPLETION` | True | 上下文补全总开关 |
| `CONTEXT_NEIGHBORS` | 1 | 每侧相邻法条数（0 = 只补章节说明） |
| `CONTEXT_INCLUDE_CHAPTER` | True | 附编/章/节说明 |
| `CONTEXT_SNIPPET_CHARS` | 200 | 相邻条文截断长度 |
| `EMBED_MODEL` | `models/bge-base-zh-v1.5` | 向量模型 |
| `BGE_QUERY_PREFIX` | — | 查询侧指令前缀（文档侧不加，BGE 官方约定） |

> **A/B 示例**：想跑纯向量基线，只需 `USE_HYBRID=False; USE_RERANK=False; USE_CONTEXT_COMPLETION=False`，代码路径不变。

---

## 7. 数据资产与重建

| 资产 | 路径 | 重建命令 |
|---|---|---|
| 法条切片（507 条） | `data/processed/criminal_law_chunks.jsonl` | `python scripts/chunk_criminal_law.py` |
| 向量库（法条 + 判例集合） | `config.CHROMA_DIR`：项目路径为纯 ASCII 时是 `data/vector/chroma_db/`，含中文时是项目所在盘根目录下的 `clp_data/vector/chroma_db/`（本机 `D:\clp_data\vector\chroma_db/`）。目录必须只含 ASCII 且为真实磁盘路径，否则 HNSW 数据文件写不出来或外部进程看不到 | `PYTHONPATH=. python scripts/build_chroma.py` |
| 判例元数据 | `data/processed/case_index.jsonl` | `python scripts/build_case_index.py` |

---

## 8. 验证与评测

```bash
# 秒级冒烟（无模型加载）：RRF 公式与排序、改写门控、上下文补全、得分过滤与全过滤回退
.venv\Scripts\python.exe tests/smoke_rag_phase4.py --mock

# 量化评测：以 JuDGE relevant_articles 为 ground truth
.venv\Scripts\python.exe -m app.eval.run_eval --eval retrieval --out-dir data/eval
```

指标：法条推荐 nDCG@k / Recall@k（`retrieval_eval`）、罪名预测多标签 F1（`charge_eval`）。

---

## 9. 已知限制与演进方向

1. **RRF 权重需实测调参**：默认等权，偏置应以评测 Recall@k 为准而非直觉。
2. **改写只发生在语义查询路径**：精确条号、范围查询走规则直达，不改写（合理设计）。
3. **上下文补全只 enrich 最终 TOP_K**：若要相邻条文也参与重排，需扩为「先补全再重排」，会放大候选规模与耗时。
4. **`RERANK_MIN_SCORE` 依赖模型标定**：建议结合业务样例的分位统计确定，避免误杀边缘相关条文。
