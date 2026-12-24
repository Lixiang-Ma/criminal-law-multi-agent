# 刑事法律智能合规研判与咨询多 Agent 平台

面向企业法务与合规团队的**刑事法律智能平台**。以《中华人民共和国刑法（2023 修正）》为唯一权威知识源，把"查法条、做法律咨询、做合规风险研判、辅助生成法律文书、反幻觉校验"整合成一套**可审计、可降级、反幻觉**的企业级能力。

> 设计哲学：**事实域封闭 + 引用可追溯 + 不答优于错答**。所有结论都能回溯到具体法条原文；检索不到或校验不通过时，宁可坦诚拒答，也不编造。

---

## 核心能力

| # | 能力 | 典型触发 |
|---|------|----------|
| 1 | 法条精准检索（语义 / 条号直取 / 编章节浏览） | "刑法第 234 条内容是什么" |
| 2 | 多轮刑事法律咨询（自动指代消解） | "什么是正当防卫" → "那防卫过当怎么处理" |
| 3 | 刑事合规风险研判（候选罪名 + 四要件 + 高/中/低风险 + 整改建议） | "业务员私刻公章签合同有什么刑事风险" |
| 4 | 刑事法律文书辅助生成（辩护词要点 / 法律意见书 / 合规整改方案） | "帮我写一份合同诈骗合规风险的法律意见书" |
| 5 | 反幻觉双重校验（程序化核验 + LLM 语义校验，校验 Agent 有唯一否决权） | 所有研判 / 文书链路必经 |
| 6 | 多轮对话记忆（session 续聊，Checkpoint 持久化） | 同一会话 ID / 前端同一会话 |
| 7 | 控辩对抗式推演（旗舰创新）：控方 / 辩方 / 合成三段人格化推演，分歧焦点驱动研判 | 研判 / 文书意图自动触发（retrieval 查条文不走对抗） |
| 8 | 真实人工复核 HITL：`interrupt()` 挂起链路，人工 ✅通过 / 🟠要求修改 / ⛔退回，`Command(resume)` 恢复 | 校验不达标或触发 RISK_HUMAN_REVIEW 时 |
| 9 | 判例并入事实域：法条 + 判例统一 `retrieved_articles`（法条优先、判例补充），类型感知去重 | 研判 / 文书意图（`case.search_precedents` 联动） |
| 10 | 三类接入方式：桌面客户端 / CLI / 零依赖 REST API | — |

---

## 目录结构（已按专业项目规范整理）

代码与数据严格分离：所有数据集、向量库、运行态数据库、评测产物统一收口到 `data/`，离线构建脚本收口到 `scripts/`，模型权重留在 `models/`（ML 惯例）。

```
langgraph/
├── app/                  # 应用代码（Python 包）
│   ├── api/              # REST API + 案件管理 + 导出（server/service/case_store/export_docx）
│   ├── graph/            # LangGraph 编排（builder/runner/state/agents/scenarios）
│   ├── rag/              # 检索层（embedder/bm25/fusion/reranker/retriever/context）
│   ├── mcp_server/       # MCP 标准工具层（law.* 工具）
│   ├── eval/             # JuDGE 量化评测台
│   ├── observability/    # 审计日志 / 结构化埋点
│   ├── security/         # JWT / RBAC / PII 脱敏 / 输出护栏
│   ├── client/           # 桌面客户端启动器（launcher.py：起本机服务 → 开原生窗口 → 关窗即停服务）
│   └── storage.py        # SQLite 连接工厂（统一并发配置）
├── desktop/              # 原生外壳（ClpShell.cs，WinForms + WebView2）与编译脚本 build.py
├── frontend/             # 客户端界面资源（index.html / core.js / app.js / consult.js / pages.js / app.css）
├── start_client.bat      # 双击启动桌面客户端（不弹命令行窗口）
├── tests/                # 冒烟测试 / 校验脚本
├── scripts/              # 离线构建脚本（一次性，非运行时依赖）
│   ├── chunk_criminal_law.py   # 刑法 .doc → 法条切片
│   ├── build_chroma.py         # 切片 → 向量库
│   └── build_case_index.py     # 判决书数据集 → 判例检索库
├── models/               # Embedding / Reranker 权重（bge-base-zh-v1.5 / bge-reranker-v2-m3）
├── data/                 # 全部数据资产（与代码分离）
│   ├── raw/              # 外部原始数据集（只读、不常改）
│   │   ├── 中华人民共和国刑法.doc  # 权威法条原文
│   │   ├── filtered_ext_all.jsonl  # 全量集（约 10 万，体积大）—— all.json 的上游来源
│   │   └── all.json             # 高质量子集（2505 条，由 filtered_ext_all.jsonl 筛选派生）
│   ├── processed/        # 离线处理产物（可由 raw 重建）
│   │   ├── criminal_law_chunks.jsonl  # 507 条法条切片
│   │   └── case_index.jsonl         # 判例元数据（BM25 + 展示卡片）
│   ├── vector/           # 向量索引
│   │   └── chroma_db/           # Chroma 持久化（507 条文 + 判例集合）
│   ├── runtime/          # 运行态数据库（随运行增长/变化，已 gitignore）
│   │   ├── auth.sqlite / auth_secret.txt   # 认证 / 多租户
│   │   ├── cases.sqlite                 # 案件管理
│   │   └── checkpoints.sqlite(+wal/shm) # LangGraph 会话检查点
│   ├── logs/             # 运行日志（mcp_tools.log / requests.jsonl）
│   └── eval/             # 评测产物（eval_report.json/md / run.log / rerank/）
├── config.py             # 单一配置中心（含路径基准 resolve_path）
├── main.py               # 命令行 / 服务入口
└── docs/                 # 文档
    ├── HIGHLIGHTS.md     # 项目亮点与面试答辩指南（多 Agent / LangGraph 体现 / 创新点）
    ├── ARCHITECTURE.md   # 系统架构与目录布局（权威参考）
    ├── USER_GUIDE.md     # 使用说明（CLI / REST API / 配置 / FAQ）
    ├── UI_GUIDE.md       # 桌面客户端逐控件详解
    ├── MCP_TOOLS.md      # MCP 工具层接口参考
    ├── RAG.md            # 检索管线设计与调参手册
    └── ENTERPRISE_REVIEW.md  # 企业级深度评估报告（架构/工程化/生态集成/改进路线图）
```

> 所有数据引用均为**相对路径**，经 `config.resolve_path()` 锚定到项目根（`BASE_DIR = 文件位置`），无论从哪个目录启动都稳定。源码中不存在硬编码绝对路径。

---

## 快速开始

### 1. 运行环境

依赖 `langgraph / openai / httpx / chromadb / sentence_transformers`，**已装在项目虚拟环境 `.venv/`**。系统默认 `python` 缺 `langgraph`，所有命令都需用 `.venv/Scripts/python.exe`。

```bash
# 真实模式需配置 DeepSeek Key（.env 已被 gitignore，请勿提交）
echo DEEPSEEK_API_KEY=sk-xxxx > .env
# 离线调试免 Key：所有命令加 --mock
```

### 2. 启动桌面客户端（最常用）

双击 `start_client.bat`，或在项目根目录执行：

```bash
.venv\Scripts\python.exe main.py --app          # 真实模式（需在 .env 配置 DEEPSEEK_API_KEY）
.venv\Scripts\python.exe main.py --app --mock   # 离线调试：本地假 LLM，免密钥
```

客户端以原生窗口打开，不经过浏览器：启动器在本机回环地址起 API，外壳（WinForms + WebView2）加载界面，
关闭窗口时服务随之停止。界面没有网页入口，API 也不对外托管页面。

### 3. 纯 API 服务（供第三方系统集成）

```bash
.venv\Scripts\python.exe main.py --serve --mock
# 接口根地址 http://localhost:8000/api/v1 ，只提供接口，不提供页面
```

### 4. 命令行

```bash
.venv\Scripts\python.exe main.py --mock "刑法第234条的内容是什么"
.venv\Scripts\python.exe main.py --scenario risk_assessment --case-facts "业务员私刻公章对外签合同" "这会有什么刑事风险"
.venv\Scripts\python.exe main.py --doc-type legal_opinion "帮我写一份合同诈骗合规风险的法律意见书"
.venv\Scripts\python.exe main.py --chat
```

### 5. 重建数据资产（可选，向量库缺失时）

脚本要 `import config`，必须把项目根放进模块路径，否则报 `ModuleNotFoundError: No module named 'config'`：

```bash
PYTHONPATH=. .venv/Scripts/python.exe scripts/chunk_criminal_law.py   # .doc → 法条切片（需先备好 data/raw/criminal_law_extracted.txt）
PYTHONPATH=. .venv/Scripts/python.exe scripts/build_chroma.py         # 切片 → 法条集合 criminal_law
PYTHONPATH=. .venv/Scripts/python.exe scripts/build_case_index.py     # 数据集 → 判例集合 criminal_cases（会覆盖 case_index.jsonl，先备份）
```

**向量库目录必须只含 ASCII 字符，且必须是磁盘上的真实路径。** 实测 chromadb 1.5.9 在含中文的目录下写不出
HNSW 数据文件，下次启动加载即报 `Error loading hnsw index`，向量召回整体失效；另外 `%LOCALAPPDATA%` 下的目录
会被某些运行环境重定向到应用容器内部，在那里建好的库外部进程完全看不到（报 `Collection [...] does not exist`）。
`config.CHROMA_DIR` 因此按此规则定位：项目路径为纯英文时用 `data/vector/chroma_db`；含非 ASCII 字符时用项目所在盘
根目录下的 `clp_data\vector\chroma_db`（本机为 `D:\clp_data\vector\chroma_db`）；也可用环境变量 `CHROMA_DIR` 指定。
详见 [docs/USER_GUIDE.md](docs/USER_GUIDE.md)。

---

## 技术栈

- **编排**：LangGraph 1.2（12 节点状态图 + 条件路由 + 有界回环 + 真实 HITL `interrupt`/`Command(resume)` 恢复 + SqliteSaver 检查点）
- **多 Agent**：同模型 + 多角色人格化（router / rewrite / retrieve 规划 / 控辩对抗三 agent / analyze / draft / validate 语义闸门），控辩对抗三段独立 system prompt
- **检索**：bge-base-zh 向量召回 + BM25 稀疏召回 → RRF 融合 → bge-reranker-v2-m3 精排
- **知识源**：《刑法》507 条（Chroma 向量库）+ JuDGE 判决书判例库
- **接口**：零依赖 `http.server` + SSE；桌面客户端通过 WebView2 宿主桥接（导出文件、打开文件、写剪贴板）
- **客户端**：Python 启动器 + WinForms/WebView2 原生外壳（`csc.exe` 现场编译，无第三方构建依赖）
- **存储**：SQLite（auth / cases / checkpoints），零 ORM、WAL + busy_timeout 统一并发
- **工程化**：JWT 多租户 + RBAC、PII 脱敏、输出护栏、审计日志、三套环境（dev/test/prod）

---

## 文档

| 文档 | 内容 |
|---|---|
| [docs/HIGHLIGHTS.md](docs/HIGHLIGHTS.md) | **项目亮点与面试答辩指南**：项目做了什么 / 多 Agent 体现在哪 / LangGraph 怎么体现 / 创新点诚实评估 / 高频追问应答 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 系统架构、目录布局、分层、LangGraph 工作流与 State、场景路由、鉴权多租户、工程化、评测 |
| [docs/USER_GUIDE.md](docs/USER_GUIDE.md) | 使用方式（桌面客户端 / CLI / REST API）、环境准备、配置中心、典型流程、FAQ |
| [docs/UI_GUIDE.md](docs/UI_GUIDE.md) | 桌面客户端逐控件详解：导航、卷宗、会话、HITL 复核、报告卡、导出与复制 |
| [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md) | MCP 工具层接口参考：4 个工具的参数、返回信封、错误码、两种调用方式 |
| [docs/RAG.md](docs/RAG.md) | 检索管线设计与调参：多轮改写、混合召回、RRF 融合、重排、上下文补全 |
| [docs/ENTERPRISE_REVIEW.md](docs/ENTERPRISE_REVIEW.md) | 企业级深度评估：代码质量、功能缺失清单、Harness/Dify 生态集成、P0–P3 改进路线图 |
