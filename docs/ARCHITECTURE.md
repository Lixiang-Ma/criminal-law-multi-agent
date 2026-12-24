# 系统架构与目录布局

> 刑事法律智能合规研判与咨询多 Agent 平台 · 权威架构参考
> 适用范围：`app/`（Python 包）+ `desktop/`（原生外壳）+ `frontend/`（客户端界面资源）+ `main.py` + `config.py` + `scripts/` + `data/` + `models/` + `tests/`

---

## 1. 设计哲学

- **事实域封闭**：只覆盖《中华人民共和国刑法（2023 修正）》507 条与 JuDGE 判决书判例，不做司法解释召回、不替代执业律师。
- **引用可追溯**：每条法律判断后必须紧跟条号；检索/文书引用范围受程序化约束，杜绝编造法条。
- **不答优于错答**：检索低置信触发兜底拒答；校验 Agent 拥有唯一否决权。
- **可降级、可审计**：三级降级兜底（向量→原文→拒答）；每次请求输出结构化审计日志。

---

## 2. 目录布局

代码与数据严格分离。所有数据集、向量库、运行态数据库、评测产物统一收口到 `data/`；离线构建脚本收口到 `scripts/`；模型权重留在 `models/`（ML 惯例）。

```
langgraph/
├── app/
│   ├── api/          server.py(零依赖 SSE 服务) · service.py(业务编排入口)
│   │                 case_store.py(案件管理 SQLite) · export_docx.py(导出) · doc_import.py · schemas.py
│   ├── graph/        builder.py(图编译+Checkpointer) · runner.py(流式/收口) · state.py · routers.py
│   │                 scenarios.py(场景路由) · rewrite.py(多轮改写) · tools.py(MCP 适配)
│   │                 agents/ intake·router·retrieve·adversarial·analyze·draft·validate·finalize·fallback·human_review
│   ├── rag/          embedder · bm25 · fusion(RRF) · reranker · retriever · case_retriever · context · store · warmup
│   ├── mcp_server/   server · registry · infra(日志/限流) · numeral(条号解析) · schemas · tools/(search_articles/get_article/filter_search/case_search)
│   ├── eval/         run_eval · retrieval_eval · charge_eval · dataset · metrics   (JuDGE 量化评测台)
│   ├── observability/ trace(审计日志) · logging
│   ├── security/     jwt · auth · rbac · sanitize(PII) · output_guard
│   ├── client/       launcher.py（桌面客户端启动器：起本机服务 → 开原生窗口 → 关窗即停服务）
│   └── storage.py    SQLite 连接工厂（WAL + busy_timeout 统一并发）
├── desktop/          ClpShell.cs（WinForms + WebView2 原生外壳：虚拟主机映射、宿主桥、窗口记忆）
│                     build.py（用系统 csc.exe 现场编译；源码更新后自动重编）
├── frontend/         index.html · core.js(内核/宿主桥/通用控件) · app.js(外壳与会话) · consult.js(研判纸张/复核单)
│                     pages.js(类案检索/案件库/用户管理/系统信息) · markdown.js · app.css · vendor/(React / htm)
├── start_client.bat  双击启动桌面客户端
├── tests/            smoke_*/verify_* 冒烟与校验脚本；client_driver.js + verify_client_e2e.py 客户端端到端验收
├── scripts/          离线构建（非运行时）：chunk_criminal_law · build_chroma · build_case_index
├── models/           bge-base-zh-v1.5 / bge-reranker-v2-m3
├── data/
│   ├── raw/          中华人民共和国刑法.doc · all.json · filtered_ext_all.jsonl
│   ├── processed/    criminal_law_chunks.jsonl · case_index.jsonl
│   ├── vector/       chroma_db/   (507 条文集合 criminal_law + 判例集合 criminal_cases)
│   ├── runtime/       auth.sqlite · auth_secret.txt · cases.sqlite · checkpoints.sqlite(+wal/shm)
│   ├── logs/          mcp_tools.log · requests.jsonl
│   └── eval/          eval_report.json/md · run.log · rerank/
├── config.py         单一配置中心（含路径基准 resolve_path）
└── main.py           命令行 / 服务 / 桌面客户端入口
```

**路径约定**：所有数据引用均为相对路径，经 `config.resolve_path(p)` 锚定到项目根
`BASE_DIR = os.path.dirname(os.path.abspath(__file__))`。源码中**不存在硬编码绝对路径**；
运行态解析出的绝对路径由 `__file__` 推导，与启动目录无关。

**向量库目录例外**：`CHROMA_DIR` 是唯一不锚定到项目根的路径。实测 chromadb 1.5.9 在含中文的目录下写不出
HNSW 数据文件，下次启动即报 `Error loading hnsw index`，向量召回整体失效；因此项目路径含非 ASCII 字符时
自动改用项目所在盘根目录下的纯英文真实路径 `D:\clp_data\vector\chroma_db`，也可用环境变量 `CHROMA_DIR` 指定。

### 关键路径映射（`config.py`）

| 配置项 | 新路径 | 说明 |
|---|---|---|
| `CHUNKS_PATH` | `data/processed/criminal_law_chunks.jsonl` | 507 条法条切片 |
| `CHROMA_DIR` | `data/vector/chroma_db`；项目路径含非 ASCII 字符时为项目所在盘根目录下的 `clp_data\vector\chroma_db`（本机 `D:\clp_data\vector\chroma_db`） | Chroma 持久化目录，必须只含 ASCII 字符且为真实磁盘路径（原因见下） |
| `CASE_INDEX_PATH` | `data/processed/case_index.jsonl` | 判例元数据（BM25 + 展示卡片） |
| `CASE_SOURCE_DEFAULT` | `data/raw/all.json` | 判例建库默认数据源 |
| `EMBED_MODEL` / `RERANKER_MODEL` | `models/bge-base-zh-v1.5` / `models/bge-reranker-v2-m3` | 向量 / 重排模型 |
| `CHECKPOINT_DB` | `data/runtime/checkpoints.sqlite` | LangGraph 会话检查点 |
| `AUTH_DB` / `_AUTH_SECRET_FILE` | `data/runtime/auth.sqlite` / `data/runtime/auth_secret.txt` | 认证 / 多租户 |
| `MCP_LOG_DIR` / `OBS_LOG_DIR` | `data/logs` | 工具日志 / 审计日志 |

---

## 3. 分层架构

```
L1 接入层   桌面客户端(desktop/ClpShell.cs + frontend/) / CLI(main.py) / REST API(app.api.server)
           桌面客户端：启动器 app/client/launcher.py 起 127.0.0.1 上的 API，外壳以虚拟主机 clp.localhost 加载界面；
           导出文件、打开文件、写剪贴板走宿主桥（postMessage），不依赖浏览器能力
   ↓
L2 编排层   LangGraph 状态图(builder/runner) —— router→gate→adversarial→analyze→[draft]→validate→finalize
   ↓
L3 工具层   MCP law.* 工具(app.mcp_server) —— 检索/条号/范围/判例，统一限流+降级+埋点
   ↓
L4 检索层   embedder + bm25 + fusion(RRF) + reranker + retriever + context   (app.rag)
   ↓
L5 知识层   Chroma(config.CHROMA_DIR) / 法条切片(data/processed) / 判例(data/raw,data/processed)
   ↓
L6 工程层   配置中心 / 审计日志 / PII 脱敏 / 输出护栏 / 流式 / 限流 / 鉴权多租户
```

---

## 4. LangGraph 工作流

一张 **12 节点状态图**，按"判定与路由分离"组织：

```
intake → router(意图识别) → retrieve(混合检索) → retrieval_gate(置信判定)
   ├─ 低置信 → 重试环(放宽 top_k / 丢过滤 / 回退原文重搜，≤2 次)
   └─ 命中(研判/文书意图) → adversarial(控辩对抗推演) → analyze(研判/咨询/起草)
                                  → draft(仅文书场景) → validate(校验)
                                                  └─ 不通过 → 回环重生成(≤1 次)
       → finalize(组装答案 + 引用卡 + 免责声明) / fallback(兜底拒答)
```

- **闸门做成真实节点**（`routers.py`）：条件边只读结果，重试计数在闸门节点递增，避免状态竞争。
- **两条有界回路**：检索重试 ≤2、校验回环 ≤1；叠加 `GRAPH_RECURSION_LIMIT=30` 防失控。
- **真实 HITL**：命中复核条件时调用 `langgraph.types.interrupt()` 暂停链路，前端提交意见后 `Command(resume=...)` 恢复（`app/graph/agents/human_review.py`）。依赖 `GRAPH_ENABLE_CHECKPOINT=True`。
- **三级降级**（`fallback.py`）：可信度逐级退化，绝不编造。

### 4.1 Agent 职责边界

| 节点 | 职责 | 只写的 State 字段 |
|---|---|---|
| `intake` | 输入清洗、PII 脱敏、场景预置 | `user_query` 规范化 |
| `router` | 意图识别（规则前置 + LLM 兜底）、RBAC 降级判定 | `intent` / `route_reason` / `query_type_hint` / `rbac_*` |
| `retrieve` | 多轮改写 + 检索规划 + 调 MCP 工具 | `rewritten_query` / `retrieved_articles` / `case_precedents` / `retrieval_*` / `tool_calls` |
| `retrieval_gate` | 置信判定、重试计数递增 | `route_decision` / `retrieval_retry` |
| `analyze` | 研判 / 咨询结论生成 | `analysis` / `risk_level` |
| `adversarial` | 控辩对抗推演：公诉/辩护双视角论证 + 合成分歧焦点，仅研判/文书意图生效 | `prosecution_view` / `defense_view` / `adversarial_summary` |
| `draft` | 文书初稿生成（仅文书场景） | `document` |
| `validate` | 反幻觉双重校验（程序化核验 + LLM 语义校验） | `validation_report` / `validation_passed` |
| `human_review` | 命中规则时 `interrupt()` 暂停等待人工 | `human_*` |
| `finalize` | 组装最终答案 + 引用卡 + 免责声明 | `final_answer` / `citations` / `disclaimer` |
| `fallback` | 兜底拒答（三级降级末端） | `final_answer` / `degraded` / `degrade_reason` |

**铁律**：节点只读需要的字段、只写自己负责的字段，禁止跨职责改写（检索节点不得写 `analysis`）。

### 4.2 GraphState 状态总线（`app/graph/state.py`）

State 是节点间**唯一的通信总线**，设计三原则：

1. **只增不覆盖**：`errors` / `warnings` / `timeline` / `tool_calls` 用 `append_list` reducer 累加，保留完整执行轨迹——法律系统出问题必须能回溯"第几步、为什么"。
2. **业务与控制分离**：重试计数、降级标记独立成组，不污染业务字段语义。
3. **可复现**：`retrieval_strategy` 记录实际生效的检索参数，任一结论都能原样重放（审计与责任界定刚需）。

| 字段组 | 关键字段 |
|---|---|
| 会话与追踪 | `trace_id` / `session_id` / `tenant_id` / `user_id` / `user_role` |
| 输入 | `user_query`（全链路只读不改）/ `chat_history` / `case_facts` / `doc_type` / `scenario` / `enterprise_profile` |
| 路由产出 | `intent` / `route_reason` / `query_type_hint` / `rbac_downgraded` / `rbac_notice` |
| 检索产出 | `rewritten_query` / `retrieved_articles`（唯一事实域，法条优先 + 判例补充）/ `case_precedents`（判例派生镜像）/ `retrieval_confidence` / `retrieval_strategy` / `tool_calls` |
| 研判与文书 | `analysis` / `risk_level` / `document` |
| 校验 | `validation_report` / `validation_passed`（唯一否决信号） |
| 控制 | `retrieval_retry` / `validation_retry` / `llm_failures` / `errors` / `warnings` / `degraded` / `degrade_reason` / `route_decision` |
| HITL | `need_human_review` / `human_feedback` / `human_review_action` / `human_review_done` / `hitl_allowed` |
| 输出 | `final_answer` / `citations` / `disclaimer` |
| 可观测 | `timeline` / `cost`（`merge_cost` 累加 token 与调用次数）/ `started_at` |

> `cost` 用自定义 reducer 累加而非覆盖：多 Agent 链路一次请求会调 3~5 次 LLM，必须累计才算得出真实成本。
> `hitl_allowed` 由调用方决定：Web `/query` 置 `True`，批处理 / 评测 / 一次性 CLI 置 `False`（链路照常跑完，仅保留文字警示）。

---

## 5. 业务场景路由（`app/graph/scenarios.py`）

| 场景 | key | 链路差异 |
|---|---|---|
| 多轮刑事法律咨询 | `consultation` | 通用分析提示词 + 咨询专属免责声明 |
| 刑事合规风险研判 | `risk_assessment` | 输出候选罪名 / 四要件 / 风险等级 / 整改建议 |
| 刑事法律文书起草 | `document` | 调 draft Agent 生成初稿（doc_type 决定模板） |

`doc_type`：`defense_points`(辩护词要点) / `legal_opinion`(法律意见书) / `compliance_plan`(合规整改方案)。
意图由 `router.py` 规则前置 + LLM 兜底推断；不填则由意图/关键词自动选场景。

---

## 6. RAG 检索管线（`app.rag`）

1. **向量召回**：`embedder.py` 用 `bge-base-zh-v1.5`（查询侧加 `BGE_QUERY_PREFIX`，文档侧不加），归一化后写入 Chroma cosine 空间。
2. **BM25 稀疏召回**：`bm25.py`（jieba 分词，缺失降级字符 n-gram）。
3. **RRF 融合**：`fusion.py` 按排名融合两通道（`RRF_VEC_WEIGHT`/`RRF_BM25_WEIGHT`，默认 1:1）。
4. **重排**：`reranker.py` 用 `bge-reranker-v2-m3` 精排，`RERANK_MIN_SCORE` 过滤低分候选。
5. **上下文补全**：`context.py` 为召回法条附编/章/节说明 + 相邻法条（`CONTEXT_NEIGHBORS`）。

关键参数见 `config.py`：`TOP_K` / `RERANK_CANDIDATES` / `FUSION_CANDIDATES` / `RRF_K` / `RETRIEVAL_MIN_SCORE`。

---

## 7. 鉴权与多租户（`app/security`）

- **认证**：零依赖 HS256 JWT（`jwt.py`），OAuth2 密码流登录；`AUTH_ENABLED=0` 退回匿名调试。
- **多租户**：用户归属租户；会话(thread)、审计日志按 `tenant_id` 隔离（`case_store`/`storage` 统一约束）。
- **RBAC**：`admin` / `lawyer` / `auditor` / `legal_staff`；权限 `READ/WRITE/AUDIT/ADMIN`。
  - 文书生成需 `WRITE`，无权限者降级为研判输出（RBAC 在主链路可见）；
  - 人工复核需 `WRITE`/`AUDIT`；`legal_staff` 仅 `READ` 可见待办但提交被 403 拦截。
- **默认引导**：库内无用户时自动建 `default` 租户 + `admin` 账号（生产请改强密码或建后删除）。

---

## 8. 工程化（`app/observability` / `app/security/output_guard`）

- **可观测性**：`trace.py` 每次请求输出结构化审计日志（`data/logs/requests.jsonl`，可脱敏）。
- **PII 脱敏**：`sanitize.py` 对输入/日志中的隐私信息脱敏（`PII_REDACT_ENABLED`）。
- **输出护栏**：`output_guard.py` 命中拒绝名单直接安全拒答（生产 `OUTPUT_GUARD_ENABLED=True`）。
- **接口限流**：`API_RATE_LIMIT_*` 令牌桶；MCP 工具层独立 `MCP_RATE_LIMIT_*` 限流。
- **环境切换**：`APP_ENV` ∈ {dev,test,prod}，经 `apply_env_profile()` 覆盖工程参数（超时/限流/护栏/校验线）。

---

## 9. MCP 工具层（`app.mcp_server`）

| 工具 | 作用 |
|---|---|
| `law.search_articles` | 法条混合检索（向量 + BM25 → RRF → 重排） |
| `law.get_article_by_number` | 按条号直取法条原文（零 LLM 成本） |
| `law.filter_search` | 按编/章/节过滤检索与分页浏览 |
| `case.search_precedents` | 类案检索（Chroma 判例集合 + BM25） |

统一能力：超时控制、令牌桶限流、RBAC（`role` 为显式调用契约）、结果兜底降级、JSON 结构化日志埋点、统一返回信封（含 `retryable` 判定）。

完整参数与错误码见 [MCP_TOOLS.md](MCP_TOOLS.md)。

---

## 10. 配置中心（`config.py`）

所有可调项集中在 `config.py`，通过环境变量 `APP_ENV` 或启动参数 `--env` 切换三套环境，无需改代码。`BASE_DIR` + `resolve_path()` 在文件顶部定义，所有数据路径据此解析。

---

## 11. 构建与运行

```bash
# 运行时（桌面客户端：原生窗口，无需浏览器；首次启动自动编译外壳）
.venv\Scripts\python.exe main.py --app [--mock] [--env prod] [--devtools]
# 或双击 start_client.bat

# 纯 REST API（供第三方系统集成；只提供接口，不提供页面）
.venv\Scripts\python.exe main.py --serve [--mock] [--env prod] [--port 9000]

# 重建数据资产（向量库/判例库缺失时；脚本要 import config，须带 PYTHONPATH=.）
PYTHONPATH=. .venv\Scripts\python.exe scripts/chunk_criminal_law.py     # 刑法 .doc → 法条切片
PYTHONPATH=. .venv\Scripts\python.exe scripts/build_chroma.py           # 切片 → 法条集合 criminal_law
PYTHONPATH=. .venv\Scripts\python.exe scripts/build_case_index.py        # 数据集 → 判例集合 criminal_cases

# 量化评测
.venv\Scripts\python.exe -m app.eval.run_eval --eval all --out-dir data/eval
```

---

## 12. 评测（`app/eval`）

用 JuDGE 判决书基准（`data/raw/all.json` 高质量子集，零越界噪声）衡量系统真实表现：
- `retrieval_eval`：法条推荐召回（nDCG@k / Recall@k）
- `charge_eval`：罪名预测（多标签 F1）
- `run_eval`：汇总输出 `data/eval/eval_report.json` + `eval_report.md`

---

## 13. 测试（`tests`）

`smoke_graph` / `smoke_mcp_tools` / `smoke_rag_phase4` / `smoke_scenarios` / `smoke_phase6` 冒烟测试；
`verify_case_search` / `verify_draft_finalize_stub` / `_api_verify` 针对性校验。
运行：`python -m pytest tests/` 或直接执行单个脚本（均走 `--mock` 可离线）。

---

## 14. 文档索引

| 文档 | 内容 |
|---|---|
| [../README.md](../README.md) | 项目门面：能力概览、目录结构、快速开始 |
| [HIGHLIGHTS.md](HIGHLIGHTS.md) | 项目亮点与面试答辩指南：项目做了什么 / 多 Agent 体现 / LangGraph 落点 / 创新点评估 / 高频追问 |
| **ARCHITECTURE.md**（本文） | 架构总览：目录布局、分层、工作流、State、场景、鉴权、工程化 |
| [USER_GUIDE.md](USER_GUIDE.md) | 使用说明：环境、CLI、REST API、配置、典型流程、FAQ |
| [UI_GUIDE.md](UI_GUIDE.md) | 桌面客户端逐控件详解（导航 / 卷宗 / 研判纸张 / HITL 复核 / 导出） |
| [MCP_TOOLS.md](MCP_TOOLS.md) | MCP 工具层接口参考：参数、返回信封、错误码、两种调用方式 |
| [RAG.md](RAG.md) | 检索管线设计与调参手册：改写 / 混合召回 / RRF / 重排 / 上下文补全 |
| [ENTERPRISE_REVIEW.md](ENTERPRISE_REVIEW.md) | 企业级深度评估报告：代码质量审查、功能缺失清单、Harness/Dify 生态集成、P0–P3 改进路线图 |
