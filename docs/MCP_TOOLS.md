# MCP 工具层接口参考

> 目标读者：调用本平台检索能力的开发者 / Agent 编排者 / MCP 宿主接入方。
> 架构位置见 [ARCHITECTURE.md](ARCHITECTURE.md) 的 L3 层；检索算法细节见 [RAG.md](RAG.md)。

工具层位于 `app/mcp_server/`，把"法条检索"能力封装成 **MCP 标准工具**。
核心设计：**工具实现不依赖 `mcp` SDK**——

- 未安装 `mcp`：LangGraph 通过 `call_tool()` **进程内直调**，零 IPC 开销，便于单测；
- 安装 `mcp` 后：`server.py` 作为**薄适配层**把同一批函数暴露为标准 MCP Server。

两条路径共用同一份实现与 Schema，不存在双份逻辑漂移。

```
app/mcp_server/
├── server.py      MCP stdio 入口（薄适配层，无业务逻辑）
├── registry.py    工具注册表：list_tools() / call_tool()    ← 两条调用路径的共同入口
├── schemas.py     4 个工具的 JSON Schema + 轻量校验器（自实现，不引 jsonschema）
├── envelope.py    统一返回信封 + 错误码 + 可重试性判定表
├── infra.py       超时 / 令牌桶限流 / 结构化日志 / RBAC 装饰器
├── numeral.py     中文条号解析（"第二百三十四条" ⇄ 234，支持"之一/之二"变体）
└── tools/         search_articles · get_article · filter_search · case_search
```

---

## 1. 工具清单

| 工具名 | 作用 | 必填参数 | 权限 | 幂等 |
|---|---|---|---|---|
| `law.search_articles` | 法条混合检索（向量 + BM25 → RRF → 重排） | `query` | READ | ✅ |
| `law.get_article_by_number` | 按条号直取法条原文（零 LLM 成本、零向量检索） | `article_ref` 或 `article_no` | READ | ✅ |
| `law.filter_search` | 按编/章/节定向检索与浏览（支持分页） | `book`/`chapter`/`section` 任一 | READ | ✅ |
| `case.search_precedents` | 类案检索（JuDGE 判例库，向量 + BM25 + 重排） | `query` | READ | ✅ |

> **选型规则（也写进了 Schema 的 description，供 LLM 自主择工具）**：
> 已知条号 → `get_article_by_number`（最快最准）；限定章节范围浏览 → `filter_search`；
> 自然语言问题/案情 → `search_articles`；找相似判例 → `case.search_precedents`。

---

## 2. 参数详解

### 2.1 `law.search_articles`

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `query` *(必填)* | string | — | 问题或案情描述，长度 ≤ `MCP_MAX_QUERY_CHARS` |
| `top_k` | integer | `TOP_K`(5) | 返回条数，上限 `MCP_MAX_TOP_K` |
| `filters` | object | — | `{编: 总则\|分则, 章: str, 节: str}`，缩小检索域 |
| `use_hybrid` | boolean | `USE_HYBRID` | 关闭则退化为纯向量召回 |
| `use_rerank` | boolean | `USE_RERANK` | 关闭可提速 1~2s，精度下降 |
| `include_scores` | boolean | false | 返回各通道明细分数（调参/评测用） |
| `snippet_chars` | integer | — | 正文截断长度，`0` = 返回全文 |

### 2.2 `law.get_article_by_number`

| 参数 | 类型 | 说明 |
|---|---|---|
| `article_ref` | string | 中文条号，如 `"第二百三十四条"` / `"第234条之一"`（由 `numeral.py` 解析） |
| `article_no` | integer | 阿拉伯数字条号，与 `article_ref` 二选一（`anyOf`） |
| `variant` | string | 条号变体，如 `"之一"` |
| `with_context` | boolean | 是否附带相邻法条 |
| `context_size` | integer | 每侧相邻条数 |

### 2.3 `law.filter_search`

| 参数 | 类型 | 说明 |
|---|---|---|
| `book` | string | `总则` / `分则`（三者至少填一个，`anyOf`） |
| `chapter` / `section` | string | 章名 / 节名，支持**模糊包含匹配** |
| `query` | string | 在过滤域内再做语义检索（可选） |
| `keyword` | string | 在过滤域内做关键词匹配（可选） |
| `top_k` / `offset` | integer | 分页（浏览整章时用） |
| `snippet_chars` | integer | 正文截断长度 |

### 2.4 `case.search_precedents`

| 参数 | 类型 | 说明 |
|---|---|---|
| `query` *(必填)* | string | 案情描述（相似度匹配主体） |
| `top_k` | integer | 返回判例数，默认 3，上限 10 |
| `crime_type` | string | 罪名过滤，如 `"合同诈骗"` |
| `use_rerank` | boolean | 是否启用交叉编码器精排 |
| `include_scores` | boolean | 返回综合分 / 各通道分 / 召回策略 |
| `snippet_chars` | integer | 判决主文截断长度（默认只返回摘要，规避长文本灌入） |

---

## 3. 统一返回信封

**所有工具无论成功失败都返回同一结构**，上层 Agent 只判断 `ok`，无需为每个工具写差异化解析，
也不必捕获跨进程异常。

```jsonc
{
  "ok": true,
  "data": { /* 成功时的业务数据；失败时为 null */ },
  "error": null,          // 失败时为 {code, message, details, retryable}
  "meta": {
    "tool": "law.search_articles",
    "version": "1.0.0",
    "trace_id": "a1b2c3...",
    "latency_ms": 128,
    "ts": "2026-08-10T15:40:00Z"
  }
}
```

### 错误码与重试策略

`retryable` 是给 LangGraph 重试逻辑用的**判定依据**，避免无效重试空转：

| 错误码 | 含义 | 可重试 |
|---|---|---|
| `TIMEOUT` | 超过工具超时阈值 | ✅ 指数退避后重试 |
| `UPSTREAM_ERROR` | 依赖故障（Chroma / 模型加载 / 磁盘） | ✅ |
| `RATE_LIMITED` | 触发令牌桶限流 | ✅ |
| `INVALID_PARAM` | 入参不合法（缺失/类型错/越界/枚举不匹配） | ❌ 立即走条件分支 |
| `NOT_FOUND` | 条号或章节不存在，过滤后无命中 | ❌ |
| `PERMISSION_DENIED` | RBAC 权限不足 | ❌ |
| `INTERNAL_ERROR` | 未预期异常兜底 | ❌ |

---

## 4. 工程化保障（`infra.py`）

| 能力 | 实现 | 配置项 |
|---|---|---|
| **超时控制** | 装饰器包裹，超时抛 `TIMEOUT` 信封 | `MCP_TOOL_TIMEOUT` |
| **限流** | 令牌桶，按工具名独立计数 | `MCP_RATE_LIMIT_*` |
| **RBAC** | `role` 作为**显式形参**参与调用契约，漏传即拒绝（不静默按匿名放行） | `permission` 字段 |
| **结构化日志** | 每次调用输出 JSON 行（工具名 / 参数摘要 / 耗时 / 结果数 / 错误码） | `MCP_LOG_DIR = data/logs` |
| **参数校验** | 自实现校验器（type/required/enum/范围/长度），50 行，免依赖审批 | `schemas.validate()` |
| **降级** | 混合检索失败 → 单通道；重排失败 → 融合序；结果不足 → 放宽兜底，每次降级写 `degraded` | 见 [RAG.md](RAG.md) |

---

## 5. 两种调用方式

### 路径 A：进程内直调（LangGraph 节点推荐）

```python
from app.mcp_server.registry import call_tool

envelope = call_tool(
    "law.search_articles",
    {"query": "私刻公章对外签合同", "top_k": 5},
    role="lawyer",          # 显式传角色，RBAC 依赖它
)
if envelope["ok"]:
    articles = envelope["data"]["articles"]
```

零 IPC 开销，便于断点调试与单元测试。`app/graph/tools.py` 是它在图侧的适配封装。

### 路径 B：标准 MCP Server（跨进程 / 跨宿主）

```bash
pip install mcp
python -m app.mcp_server.server     # stdio 传输
```

MCP 宿主（Claude Desktop 等）配置示例，`cwd` 填**你本地的项目根目录绝对路径**：

```json
{
  "mcpServers": {
    "criminal-law-tools": {
      "command": "python",
      "args": ["-m", "app.mcp_server.server"],
      "cwd": "<项目根目录>"
    }
  }
}
```

---

## 6. 验证

```bash
.venv\Scripts\python.exe tests/smoke_mcp_tools.py       # 工具层冒烟（Schema / 信封 / 错误码 / 限流）
.venv\Scripts\python.exe tests/verify_case_search.py    # 类案检索专项校验
```

---

## 7. 已知限制

1. **只读工具**：当前 4 个工具均为 READ，无写操作；写能力（如案件落库）走 REST API 而非 MCP。
2. **单机部署**：限流为进程内令牌桶，多副本部署需换成集中式（Redis）计数。
3. **判例仅返回摘要**：`case.search_precedents` 的判决主文默认截断，避免长文本灌入大模型上下文。
