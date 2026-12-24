# 刑事法律智能合规研判与咨询多 Agent 平台 · 用户说明文档

> 面向使用者（法务 / 合规 / 开发联调）的一份完整说明：本系统**是什么、能做什么、怎么用**。
>
> 相关文档：[ARCHITECTURE.md](ARCHITECTURE.md) 架构与目录布局 · [UI_GUIDE.md](UI_GUIDE.md) 桌面客户端逐控件详解 · [MCP_TOOLS.md](MCP_TOOLS.md) 工具接口参考 · [RAG.md](RAG.md) 检索调参手册

---

## 一、系统概述

这是一个**面向企业法务与合规团队的刑事法律智能平台**。它以《中华人民共和国刑法（2023 修正）》为唯一权威知识源，把"查法条、做法律咨询、做合规风险研判、辅助生成法律文书、反幻觉校验"整合成一套可审计、可降级、反幻觉的企业级能力。

系统的核心设计哲学是：**事实域封闭 + 引用可追溯 + 不答优于错答**。所有结论都要求能回溯到具体法条原文，检索不到或校验不通过时，宁可坦诚拒答，也不编造。

技术上它由三部分构成：

- **RAG 检索底座**：`bge-base-zh` 向量召回 + BM25 稀疏召回 → RRF 融合 → `bge-reranker-v2-m3` 精排，覆盖 507 条刑法条文（已构建于 `config.CHROMA_DIR`）。
- **LangGraph 多 Agent 编排**：一张 12 节点状态图，含检索重试环与校验回环两个有界回路，支持真实 HITL 中断恢复。
- **三种使用入口**：桌面客户端（原生窗口，最常用）、命令行（CLI）、零依赖 REST API。

---

## 二、核心功能（能做什么）

| # | 功能 | 说明 | 典型触发 |
|---|------|------|----------|
| 1 | **法条精准检索** | 语义查找法条、按条号直取（"第 234 条"）、按编章节范围浏览；直出原文，零 LLM 成本 | "刑法第 234 条内容是什么" |
| 2 | **多轮刑事法律咨询** | 罪名、量刑、构成要件问答；连续追问自动指代消解 | "什么是正当防卫" → "那防卫过当怎么处理" |
| 3 | **刑事合规风险研判** | 输入行为事实，输出候选罪名、四要件比对、高/中/低三级风险、整改建议 | "业务员私刻公章签合同有什么刑事风险" |
| 4 | **刑事法律文书辅助生成** | 三类模板初稿：辩护词要点 / 法律意见书 / 合规整改方案 | "帮我写一份合同诈骗合规风险的法律意见书" |
| 5 | **反幻觉双重校验** | 程序化核验引用真伪 + LLM 语义校验，校验 Agent 有唯一否决权 | 所有研判 / 文书链路必经 |
| 6 | **多轮对话记忆** | 带 session 续聊，历史上下文透传，SQLite Checkpointer 持久化续跑 | 同一 `--session` / 客户端同一卷宗 |
| 7 | **案件管理与报告归档** | 咨询报告可保存到「案件库」中的案件，支持多份追加、查看、导出、删除 | 客户端「保存到案件」 |
| 8 | **三类接入方式** | 桌面客户端、CLI 调试、REST API 集成 | 见下文"使用方式" |

**重要边界（务必知悉）**
- 本系统**只覆盖刑法条文与判例**，不做司法解释召回、不替代执业律师。
- 回答末尾始终附**免责声明**：仅供参考，不构成正式法律意见。
- 命中"教唆违法 / 规避监管"类高敏提问时，输出护栏会直接拒绝回答（生产环境开启）。

---

## 三、系统架构（简要）

```
                     ┌──────────────────────────────────────────┐
  用户问题  ───────► │  L1 接入层：桌面客户端 / CLI / REST API  │
                     └───────────────┬──────────────────────────┘
                                     ▼
                     ┌──────────────────────────────────────────┐
                     │  L2 编排层：LangGraph 状态图（12 节点）    │
                     │  router → *_gate(判定) → analyze → ...     │
                     └───────────────┬──────────────────────────┘
                                     ▼
                     ┌──────────────────────────────────────────┐
                     │  L3 工具层：MCP law.* 工具（语义/条号/范围/判例）│
                     └───────────────┬──────────────────────────┘
                                     ▼
                     ┌──────────────────────────────────────────┐
                     │  L4 检索层：向量 + BM25 → RRF → Rerank     │
                     │  L5 知识层：Chroma(507 条文) / 法条切片 / 判例 │
                     └───────────────┬──────────────────────────┘
                                     ▼
                     ┌──────────────────────────────────────────┐
                     │  L6 工程层：配置中心 / 审计日志 / PII 脱敏  │
                     │  / 输出护栏 / 流式输出 / 限流 / 鉴权多租户  │
                     └──────────────────────────────────────────┘
```

**核心工作流（单条链路）**

```
router(意图识别) → retrieval_gate(检索+置信判定)
   ├─ 低置信 → 重试环（放宽 top_k / 丢过滤 / 回退原文重搜，最多 2 次）
   └─ 命中   → adversarial(控辩对抗推演) → analyze(研判/咨询/起草) → draft(文书场景) → validate(校验)
                                                          └─ 不通过 → 回环重生成（最多 1 次）
       → finalize(组装答案 + 引用卡 + 免责声明)
```

判定与路由分离：引入 `*_gate` 闸门节点专门做判断、计数、留痕，条件边只读取结果。两条有界回路失败时均**带警示输出并转人工（HITL 中断）**，绝不编造。

---

## 四、环境准备

### 1. 运行解释器（关键）

本项目依赖 `langgraph / openai / httpx / chromadb / sentence_transformers`，**已安装在项目内的虚拟环境** `.venv/` 中。系统默认 `python`（anaconda）**没有** `langgraph`，因此所有命令都必须用项目虚拟环境解释器：

```bash
# Windows（项目根目录 C:\pycharmprojects\langgraph 下）
.venv\Scripts\python.exe main.py "刑法第234条的内容是什么" --mock
```

> 下文所有 `python main.py ...` 均指用 `.venv/Scripts/python.exe` 运行，请按需替换前缀。

### 2. API Key（真实模式需要）

真实调用大模型需在环境变量或 `.env` 文件中配置 DeepSeek Key（`.env` 已被 `.gitignore` 忽略，请勿提交）：

```bash
# 方式一：环境变量
export DEEPSEEK_API_KEY="sk-xxxx"

# 方式二：项目根目录创建 .env
echo DEEPSEEK_API_KEY=sk-xxxx > .env
```

如果不想配置 Key，或离线调试，加 `--mock` 即可走本地假 LLM，无需网络。

### 3. 数据资产（已就绪，统一收口在 `data/`）

- `config.CHROMA_DIR`：507 条刑法条文向量库（+ 判例集合）。本机项目路径含中文，实际目录是 `D:\clp_data\vector\chroma_db\`（原因见第九节）
- `data/processed/criminal_law_chunks.jsonl`：法条结构化切片
- `data/raw/filtered_ext_all.jsonl`：判例全量集（约 10 万条，体积大）—— 是 `all.json` 的上游来源
- `data/raw/all.json`：判例高质量子集（2505 条），由 `filtered_ext_all.jsonl` 筛选派生（默认建库源，零越界噪声）
- `data/raw/中华人民共和国刑法.doc`：权威法条原文
- `models/`：`bge-base-zh-v1.5` 与 `bge-reranker-v2-m3`

> 判例数据血缘：`filtered_ext_all.jsonl`（全量集，约 10 万条）是 `all.json`（高质量 2505 子集）的上游来源，二者经 `build_case_index.py` 汇入 `case_index.jsonl` + Chroma 判例库。

如向量库缺失，可运行离线构建脚本重新生成（见第六节）。

---

## 五、使用方式一：命令行（CLI）

入口为 `main.py`。常用命令与含义如下：

| 命令 | 作用 |
|------|------|
| `python main.py "问题"` | 单次问答（非流式，带执行摘要） |
| `python main.py --stream "问题"` | 流式输出（进度事件 + 答案分块） |
| `python main.py --mock "问题"` | 假 LLM 模式，免 Key / 离线可跑 |
| `python main.py --session SID "问题"` | 指定会话 ID，多轮续聊 |
| `python main.py --scenario risk_assessment "问题"` | 强制走"风险研判"场景 |
| `python main.py --doc-type legal_opinion "问题"` | 强制文书类型（起草场景生效） |
| `python main.py --case-facts "案情" "问题"` | 补充案情描述（研判 / 文书） |
| `python main.py --role lawyer "问题"` | 切换 RBAC 角色（lawyer / legal_staff / auditor） |
| `python main.py --history "上一轮" "当前问题"` | 显式多轮历史（可重复 --history） |
| `python main.py --chat` | 进入交互式多轮对话循环 |
| `python main.py --render-mermaid` | 打印 Graph 的 Mermaid 拓扑后退出 |
| `python main.py --serve [--mock] [--env prod] [--port 9000]` | 启动纯 REST API 服务（只提供接口，不提供页面） |
| `python main.py --app [--mock]` | 启动桌面客户端（原生窗口，无需浏览器） |
| `python main.py --app --devtools` | 桌面客户端 + 开发者工具（调试用） |

### 场景参数取值

- `--scenario`：`consultation`（法律咨询） / `risk_assessment`（风险研判） / `document`（文书起草）；不填则自动推断。
- `--doc-type`（文书起草时）：`defense_points`（辩护词要点） / `legal_opinion`（法律意见书） / `compliance_plan`（合规整改方案）。
- `--role`：`lawyer` / `legal_staff` / `auditor`。

### 实操示例

```bash
# 1) 离线跑通一条法条检索
.venv\Scripts\python.exe main.py --mock "刑法第234条的内容是什么"

# 2) 风险研判（真实模式，需 Key）
.venv\Scripts\python.exe main.py --scenario risk_assessment --case-facts "业务员私刻公司公章对外签合同" "这会有什么刑事风险"

# 3) 生成法律意见书（文书起草）
.venv\Scripts\python.exe main.py --doc-type legal_opinion "帮我写一份关于合同诈骗合规风险的法律意见书"

# 4) 多轮咨询（自动指代消解）
.venv\Scripts\python.exe main.py --history "什么是正当防卫" "那防卫过当怎么处理"

# 5) 交互式多轮
.venv\Scripts\python.exe main.py --chat
#   进入后：直接输入问题；/stream 切换流式；/role lawyer 切换角色；exit 退出

# 6) 启动纯 API 服务（MOCK 免 Key）
.venv\Scripts\python.exe main.py --serve --mock
```

CLI 执行结束会打印一份**执行摘要**，包含链路路径、意图、召回法条数、风险等级、校验得分、是否降级、重试次数、成本与耗时、trace_id，便于排障。

---

## 六、使用方式二：REST API

启动服务（`.venv/Scripts/python.exe main.py --serve --mock` 或 `--env prod`）。服务**只提供接口，不托管任何页面**：
根路径 `/`、`/index.html` 一律返回 404。给第三方系统集成时用这种方式；日常使用请用桌面客户端。

### 端点一览

| 方法 | 路径 | 权限 | 说明 |
|------|------|------|------|
| `POST` | `/api/v1/auth/login` | 公开 | 登录，签发 JWT |
| `GET` | `/api/v1/auth/me` | 登录 | 当前身份与权限 |
| `GET` | `/api/v1/auth/users` | ADMIN | 本租户用户列表 |
| `POST` | `/api/v1/auth/register` | ADMIN | 新建用户 |
| `POST` | `/api/v1/auth/users/update` | ADMIN | 改角色 / 启用禁用 / 删除用户 |
| `POST` | `/api/v1/query` | 登录 | 核心问答接口；`stream=true` 时返回 SSE 流 |
| `POST` | `/api/v1/query/resume` | 登录 + 复核权限 | 提交人工复核结论并从中断点恢复 |
| `GET` | `/api/v1/query/pending?session_id=` | 登录 | 某会话是否有待复核 |
| `GET` | `/api/v1/health` | 公开 | 健康检查 + 预热 / 环境状态 |
| `GET` | `/api/v1/mermaid` | 登录 | Graph 拓扑源码（纯文本） |
| `POST` | `/api/v1/cases/search` | 登录 | 类案检索 |
| `GET` | `/api/v1/cases`、`/api/v1/cases/{id}` | 登录 | 案件列表 / 详情 |
| `POST` | `/api/v1/cases`、`/api/v1/cases/{id}/{action}` | WRITE | 创建案件、报告归档、材料导入、编辑、归档、删除 |
| `POST` | `/api/v1/export/docx` | WRITE | 导出 Word 文档 |

> 桌面客户端启动时，API 只监听 `127.0.0.1`，且只允许来自外壳虚拟主机（`http://clp.localhost`）的跨域请求。

### 统一响应信封

```json
{
  "code": 0,
  "message": "ok",
  "data": { "answer": "...", "citations": [...], "summary": {...} },
  "trace_id": "...."
}
```

`code != 0` 表示错误（4xx 业务码 / 5xx 系统码）。

### `/api/v1/query` 请求体

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `query` | string | ✅ | 用户问题（≤1000 字符） |
| `scenario` | string | — | `consultation` / `risk_assessment` / `document` |
| `doc_type` | string | — | `defense_points` / `legal_opinion` / `compliance_plan` |
| `session_id` | string | — | 多轮续聊会话 ID |
| `user_id` | string | — | 用户标识，默认 `anonymous` |
| `user_role` | string | — | `lawyer` / `legal_staff` / `auditor` |
| `chat_history` | list | — | 历史轮次 `[{role, content}]`，用于指代消解 |
| `case_facts` | string | — | 案情描述（研判 / 文书） |
| `stream` | bool | — | 是否 SSE 流式，默认 false |
| `typewriter` | bool | — | 是否逐字打字机效果 |

### 调用示例

```bash
# 非流式
curl -X POST http://localhost:8000/api/v1/query \
  -H "Content-Type: application/json" \
  -d '{"query":"刑法第234条的内容是什么","stream":false}'

# 流式（SSE，每行 data: {...}）
curl -N -X POST http://localhost:8000/api/v1/query \
  -H "Content-Type: application/json" \
  -d '{"query":"帮我分析业务员私刻公章的刑事风险","stream":true}'

# 健康检查
curl http://localhost:8000/api/v1/health
```

流式事件类型：`progress`（进度）/`answer`（答案分块）/`citations`（引用卡）/`done`（含 summary）/`error` / `interrupt`（HITL 待复核）。

---

## 七、使用方式三：桌面客户端

双击 `start_client.bat`，或执行 `.venv/Scripts/python.exe main.py --app`（离线调试加 `--mock`）。
客户端以原生窗口打开，不经过浏览器；关闭窗口，本机服务随之停止。

客户端能力：

- **咨询研判**：卷宗（会话）管理、场景与文书类型选择、补充案情、流式研判；每轮回答固化为一张「研判意见」或「法律文书」，
  带风险等级、依据、校验得分、耗时等指标，可保存到案件、导出 Word、复制全文。
- **人工复核**：高风险或校验未通过的结论会停下呈请签批（认可出具 / 要求修改 / 退回），提交后链路从复核闸门继续；
  重启客户端后未处理的复核仍在。
- **类案检索**：按案情查相似判例，显示实际走的检索路线与降级提示。
- **案件库**：案件与多份报告、材料的管理和导出。
- **用户管理**（管理员）：角色、启用状态、新建用户。
- **系统信息**：运行状态与编排图（连线图 / 源码）。

> 客户端本质上是对 REST API 的可视化封装，但导出文件、打开文件、写剪贴板由外壳（宿主）完成。
> **逐控件说明、复核操作、导出细节见 [UI_GUIDE.md](UI_GUIDE.md)。**

---

## 八、配置中心（运维可调）

单一配置中心为 `config.py`，通过环境变量 `APP_ENV` 或启动参数 `--env` 切换三套环境，无需改代码：

| 环境 | 用途 | 关键差异 |
|------|------|----------|
| `dev`（默认） | 本地联调 | 日志最详细、限流最宽、关闭输出护栏 |
| `test` | 自动化测试 | 快速失败、不预热（MOCK 居多）、日志收敛 |
| `prod` | 生产 | 更紧超时与限流、开启 PII 脱敏 + 输出护栏、校验线 75 |

切换方式（任选其一）：

```bash
export APP_ENV=prod
# 或
python main.py --serve --env prod
```

其他常用可调项（见 `config.py` 注释）：
- `DEEPSEEK_MODEL`：默认 `deepseek-v4-flash`，更强推理改 `deepseek-v4-pro`。
- `TOP_K` / `RERANK_CANDIDATES` / `RRF_K`：检索与重排参数。
- `RETRIEVAL_MIN_SCORE` / `VALIDATION_PASS_SCORE`：检索置信阈值与校验通过线。
- `PII_REDACT_ENABLED` / `OUTPUT_GUARD_ENABLED`：隐私脱敏与内容护栏开关。
- `API_RATE_LIMIT_*` / `API_REQUEST_TIMEOUT`：接口限流与超时。

---

## 九、重建数据资产（可选）

向量库 / 判例库缺失或需重建时，用 `scripts/` 下的离线构建脚本。脚本要 `import config`，所以必须把项目根放进模块路径
（`PYTHONPATH`），直接运行会报 `ModuleNotFoundError: No module named 'config'`：

```bash
# 在项目根目录执行（Git Bash / WSL）
PYTHONPATH=. .venv/Scripts/python.exe scripts/chunk_criminal_law.py   # 刑法 .doc → 法条切片
PYTHONPATH=. .venv/Scripts/python.exe scripts/build_chroma.py         # 切片 → 法条集合 criminal_law
PYTHONPATH=. .venv/Scripts/python.exe scripts/build_case_index.py     # 判决书数据集 → 判例集合 criminal_cases
```

```powershell
# PowerShell
$env:PYTHONPATH = (Get-Location).Path
.venv\Scripts\python.exe scripts\build_case_index.py
```

判例库会覆盖 `data/processed/case_index.jsonl`，并删掉后重建 `criminal_cases` 集合（不影响同目录的法条集合 `criminal_law`），
执行前先备份向量库目录与 `data/processed/case_index.jsonl`。

### 向量库目录必须只含 ASCII 字符，且必须是真实磁盘路径

实测一（chromadb 1.5.9，2026-12-13）：库目录路径含中文时，HNSW 数据文件（`data_level0.bin` / `header.bin` /
`length.bin` / `link_lists.bin`）写不出来，段目录里只剩 `index_metadata.pickle`；下次启动加载即报
`Error loading hnsw index`，类案检索只剩关键词一路、界面提示"向量召回失败"。同一批 2505 条数据放在纯英文目录下全部可精确查回。
写入累计不足 1000 条（同步阈值）时不会触发落盘，所以 507 条的法条集合当时看不出问题。

实测二（同日）：**不要把库放在 `%LOCALAPPDATA%` 下。** 该目录在某些运行环境中会被重定向到应用容器内部
（`fsutil hardlink list` 显示真实位置在 `AppData\Local\Packages\…\LocalCache\Local\…`），在那里建好的库，
外部命令行进程完全看不到，表现为 `Collection [criminal_cases] does not exist`、向量一路连不上、界面提示
"本次检索有环节没跑成"。因此一律用磁盘上的真实路径。

`config.CHROMA_DIR` 按下面的顺序定位，两个集合（`criminal_law`、`criminal_cases`）共用这一个目录：

| 顺序 | 条件 | 实际目录 |
|---|---|---|
| 1 | 设置了环境变量 `CHROMA_DIR` | 该值（相对路径按项目根解析） |
| 2 | 项目路径为纯 ASCII | `data/vector/chroma_db` |
| 3 | 项目路径含非 ASCII 字符（如本机 `D:\文档\…`） | 项目所在盘根目录下的 `clp_data\vector\chroma_db`（本机 `D:\clp_data\vector\chroma_db`） |

把项目整体移到纯英文路径后无需改任何代码；换目录后用上面的命令把两个集合各重建一次即可。

---

## 十、典型使用流程（按场景）

**场景 A · 查一条法条**
> 直接问"第 XX 条内容"，系统识别为检索意图，直出法条原文，不经 LLM 研判，零成本。

**场景 B · 法律咨询**
> 提一个罪名 / 量刑问题 → 选"法律咨询"或直接问 → 多轮追问自动带上历史上下文 → 末尾附咨询场景特别提示。

**场景 C · 合规风险研判**
> 选 `risk_assessment`，用 `--case-facts` 或正文中描述行为事实 → 输出候选罪名 + 四要件比对 + 高/中/低风险 + 整改建议；高风险会触发 HITL 中断，需在客户端提交复核意见后恢复。

**场景 D · 文书起草**
> 选"文书起草"并指定 `doc_type`（辩护要点 / 法律意见书 / 整改方案）→ draft Agent 生成初稿 → validate Agent 把关引用真实性 → 输出带引用卡与免责声明的文书。

**场景 E · 报告归档**
> 咨询/研判/文书结果在桌面客户端可「保存到案件」；同一案件支持多份报告追加，详见案件库页。

---

## 十一、注意事项与已知局限

1. **必须用项目虚拟环境**：`.venv/Scripts/python.exe`；系统 `python` 缺 `langgraph`，直接运行会报错。
2. **联网 / Key**：真实模式需 `DEEPSEEK_API_KEY`；离线调试一律加 `--mock`。
3. **性能瓶颈**：rerank 在 CPU 上约 7~21s，已通过"编译图时预热模型"缓解；首次冷启动可能偏慢属正常。
4. **会话持久化**：会话经 SQLite Checkpointer 落地到 `data/runtime/checkpoints.sqlite`，进程重启 / 多进程均可续跑；客户端的会话列表与卡片快照存在本机界面数据目录，切换卷宗后回答完整恢复。
5. **已落地能力**：类案检索（`case.search_precedents` + 判例 Chroma 集合）、案件管理与报告归档（`case_store` SQLite + 多份追加）、审计落库（`observability/trace` 写 `data/logs/requests.jsonl`）、真实 HITL 中断恢复。
6. **控辩对抗式多智能体**（创新旗舰）：研判/文书链路在 `analyze` 前插入控方（公诉视角）与辩方（辩护视角）双视角对抗推演，合成「共识 / 分歧焦点」交由主研判重点回应；任一方失败安全降级，绝不中断主链路。
7. **仍按设计边界不覆盖**：司法解释召回、规则合规校验（`compliance.check_rules` 为预留扩展点）；系统只基于已收录刑法条文，不替代执业律师。
8. **回答仅供参考**：重大事项请咨专业律师。

---

## 十二、常见问题速查

| 现象 | 原因 / 解决 |
|------|------|
| `ModuleNotFoundError: langgraph` | 用了系统 `python`，改用 `.venv/Scripts/python.exe` |
| 真实模式无回答 / 超时 | 未配 `DEEPSEEK_API_KEY` 或网络不通；先用 `--mock` 验证链路 |
| 首次请求特别慢 | rerank 冷加载；已预热，后续正常 |
| 回答附"未能检索到匹配法条" | 检索低置信触发兜底拒答；补充案情要素或指明条号 |
| 高风险问题被拒答 | 命中输出护栏拒绝名单（生产环境）；属预期行为 |
| 切换会话后回答丢失 | 不应发生；若复现，检查 `data/runtime/checkpoints.sqlite` 是否可写、界面数据目录是否被清空 |
| 启动客户端提示缺 WebView2 | 安装「Microsoft Edge WebView2 Evergreen Runtime」后重试 |

---

*已落地能力全景：RAG 检索底座 → MCP 标准工具层 → LangGraph 多 Agent 编排（含控辩对抗推演）→ 三类业务场景 → 工程化加固（可观测/护栏/限流）→ 认证多租户与 RBAC → 案件管理与真实 HITL。*
