# 项目亮点与面试答辩指南（HIGHLIGHTS）

> 本文档回答四个问题：**① 这个项目具体做了什么？② 多 Agent 体现在哪里？③ LangGraph 怎么体现？④ 让面试官认可的点在哪里——还是不存在创新点？**
> 全文基于真实代码（文件:行号为证据），不夸大。建议面试前通读一遍，并把 §6 的追问自己口述演练一遍。

---

## 0. 一句话定位

**面向企业法务/合规的刑事法律智能平台**：以《刑法（2023 修正）》507 条 + 2505 条判决书判例为知识源，用 **LangGraph 12 节点状态图** 编排「检索 → 控辩对抗推演 → 研判/文书 → 反幻觉校验 → 人工复核 → 出具」全链路，产出**可审计、可追溯、可降级、反幻觉**的法律咨询与合规报告。

核心设计哲学：**事实域封闭 + 引用可追溯 + 不答优于错答**（检索不到或校验不通过时宁可拒答，不编造）。

---

## 1. 这个项目具体做了什么

### 1.1 能力全景（10 项，全部已落地）

| # | 能力 | 一句话说明 |
|---|---|---|
| 1 | 法条精准检索 | 语义检索 / 条号 O(1) 直取 / 编章节浏览，三种形态（`law.search_articles` / `law.get_article_by_number` / `law.filter_search`） |
| 2 | 多轮法律咨询 | 自动指代消解（rewrite 节点），"什么是正当防卫" → "那防卫过当呢" 可续聊 |
| 3 | 刑事合规风险研判 | 候选罪名 + 四要件 + 高中低风险评级 + 整改建议 |
| 4 | 法律文书辅助生成 | 辩护词要点 / 法律意见书 / 合规整改方案 |
| 5 | 反幻觉双重校验 | 程序化核验（引用真实性/一致性/漏引）+ LLM 语义校验，校验 Agent 有唯一否决权 |
| 6 | 多轮记忆 | LangGraph Checkpoint（SqliteSaver）持久化，进程重启不丢 |
| 7 | 控辩对抗推演（旗舰） | 控方/辩方/合成三段人格化推演，分歧焦点驱动研判 |
| 8 | 真实 HITL 人工复核 | `interrupt()` 挂起链路，人工 ✅/🟠/⛔，`Command(resume)` 恢复 |
| 9 | 判例并入事实域 | 法条+判例统一 `retrieved_articles`，类型感知去重，应用类问题有判例可溯源 |
| 10 | 工程化底座 | JWT 多租户 + RBAC 三层强制、PII 脱敏、输出护栏、全链路审计、三套环境 |

### 1.2 架构分层（五层）

```
客户端层 desktop/ClpShell.cs（WinForms + WebView2 原生外壳）+ frontend/（React/htm：SSE 实时渲染、研判纸张、HITL 复核单、控辩对抗、宿主桥）
  │        REST + SSE（零依赖 http.server，只监听 127.0.0.1）；导出/打开文件/写剪贴板走宿主桥
接口层   app/api/server.py（query / resume / cases / auth / export）
  │
编排层   app/graph/（LangGraph：builder 装配 12 节点 + runner 驱动流式 + state 45 字段）
  │        agents/ 10 个节点实现；llm.py 统一模型工厂；prompts.py 人格化 prompt 库
  │
工具层   app/mcp_server/（MCP 标准注册表：进程内 call_tool 与 stdio 双路径，超时/限流/权限/审计统一封装）
  │
数据层   app/rag/（bge 向量 + BM25 + RRF 融合 + rerank 精排；Chroma 双集合）
         SQLite（auth / cases / checkpoints，WAL + busy_timeout 统一并发）
```

### 1.3 典型链路（一条真实研判请求走完的路径）

```
用户提问 → intake(解析) → router(意图识别+RBAC降级) → retrieve(混合检索+判例并入)
  → retrieval_gate(置信判定，低置信重试≤2) → adversarial(控/辩/合成三段推演)
  → analyze(研判) → [draft(文书场景)] → validate(程序化+语义双重校验)
  → validation_gate(不过则回环重生成≤1) → human_review(interrupt 挂起，人工复核)
  → finalize(组装答案+引用卡+免责声明) / fallback(兜底拒答)
```

---

## 2. 多 Agent 体现在哪里（诚实版）

### 2.1 事实：是「同模型 + 多角色人格化」的多 Agent，不是多物理模型

项目中**调用 LLM 的节点有 8 处**，每个都有独立的 system prompt 人格（`app/graph/agents/*` + `llm.py`）：

| Agent 角色 | 文件 | 人格/职责 |
|---|---|---|
| 意图路由器 | `routers.py` / `router` | 判断"查条文/咨询/研判/文书"，并执行 RBAC 降级 |
| 查询改写 | `rewrite.py` | 多轮指代消解，把口语问题改写为检索友好 query |
| 检索规划 | `retrieve.py` | 决定检索策略（工具/参数/重试），并调用 MCP 工具 |
| **控方** | `adversarial.py` | 公诉视角立论，给出入罪理由与引用 |
| **辩方** | `adversarial.py` | 辩护视角反驳，给出出罪/从轻理由与引用 |
| **合成** | `adversarial.py` | 归纳共识/分歧，输出"建议重点回应"驱动研判 |
| 研判 Agent | `analyze.py` | 基于事实域产出法律分析 |
| 起草 Agent | `draft.py` | 文书意图下生成文书 |
| 校验 Agent | `validate.py` | 语义校验，有**唯一否决权** |

### 2.2 为什么这叫"多 Agent"而非"单 prompt 多轮"

- **每个 Agent 只在图的特定位置、只看到自己需要的那部分 State**（事实域/上下文按节点裁剪），不是"一个 prompt 从头到尾"。
- **它们之间通过 State 总线交换结构化解**，不是对话式往返——控辩分歧以 JSON 结构写回 State，analyze 只消费 `adversarial_summary`。
- **有独立的"裁决"关系**：validate Agent 能否决 analyze 的结论（语义闸门），这是多 Agent 里"checker > generator"的经典结构。

### 2.3 面试官可能质疑："这不就是多 prompt 吗？"

正确应答（照这个思路说）：
> "是的，控辩用的是同一个基础模型——这是**有意的成本决策**：对抗是观点碰撞而非能力碰撞，同模型 + 不同立场反而更可控、可复现。但多 Agent 的价值不在'多个模型'，而在**角色分工 + 状态隔离 + 裁决关系**：每个节点只看自己的输入输出、有明确的职责边界、下游有否决权，这套编排保证了单模型也能实现'立论-反驳-裁决'的完整对抗链。架构上模型是可替换的——`llm.py` 已支持按角色传 `model` 参数，`config.ADVERSARIAL_MODEL` 一行配置就能让控辩用不同模型。"

---

## 3. LangGraph 怎么体现（逐概念对号入座）

| LangGraph 概念 | 本项目落点 | 证据 |
|---|---|---|
| `StateGraph` + 节点 | 12 个节点（intake/router/retrieve/retrieval_gate/adversarial/analyze/draft/validate/validation_gate/human_review/fallback/finalize） | `app/graph/builder.py:64-122` |
| 类型化 `State` + 字段 | 45 个字段，分业务/控制/审计三组 | `app/graph/state.py:61-137` |
| **Reducer** | `append_list`（tool_calls 累加）、`merge_cost`（token 用量合并） | `state.py:26,37` |
| **条件边 / 路由** | 5 个条件边（after_intake / after_router / after_retrieval_gate / after_analyze / after_validation_gate） | `app/graph/routers.py:28,35,92,101,156` |
| **有界回环** | 检索重试环（≤2）+ 校验回环（≤1），叠加 `recursion_limit=30` 防失控 | `config.py:157` |
| **HITL interrupt** | `human_review` 节点 `interrupt(payload)` 真正挂起，人工选择后 `Command(resume=...)` 同一 thread 恢复 | `human_review.py:152` / `runner.py:149` |
| **Checkpointer** | SqliteSaver + WAL + busy_timeout（含并发踩坑修复注释），进程重启对话不丢 | `builder.py:188-234` |
| **流式执行** | `stream()` 逐事件 yield，8 种事件类型（progress/adversarial/meta/answer/citations/interrupt/done/error）推给前端 SSE | `runner.py:195-207` |
| 确定性节点 vs LLM 节点 | 8 处调 LLM（人格化 Agent），6 处纯确定性逻辑（intake/gate/human_review/fallback/finalize） | §2.1 |

一句话总结 LangGraph 的用法：**图是骨架（路由+闸门+回环+挂起），State 是总线（结构化交换），checkpointer 是记忆（可恢复），stream 是通道（实时反馈）**——不是把 LangGraph 当装饰，图的每个机制都被用到了真实链路里。

---

## 4. 让面试官认可的点（按说服力排序）

### 4.1 第一梯队：真实工程深度（最有说服力）

1. **反幻觉架构（事实域封闭）**——最核心卖点。所有下游节点只能引用 `retrieved_articles` 事实域；`analyze.py:61` 内置程序化引用核验剔除模型"编造"的法条；`validate` 双重校验有唯一否决权；检索不到就拒答。**这是法律 AI 最硬的专业痛点，且方案可讲深**（怎么核验、怎么防漏引、怎么降级）。
2. **真实 HITL 中断-恢复**——`interrupt()` 暂停 + `Command(resume)` 同 thread 恢复 + SqliteSaver 持久化，不是伪 HITL（前端弹个按钮那种）。可现场演示：链路挂起 → 人工选择 → 从断点继续。
3. **RBAC 三层强制**——工具层（MCP infra 校验）、图路由层（意图降级）、HTTP 接口层（写操作强校验）三层都拦，且 `legal_staff` 提"文书"意图会被路由主动降级为"分析"。权限不是摆设。
4. **混合检索四级降级链**——向量→BM25→RRF→rerank，每级独立可开关、逐级降级不中断（`retriever.py:12-17`）。工程上"优雅降级"是高频面试点。

### 4.2 第二梯队：扎实的系统设计

5. **控辩对抗式推演**——组织/流程创新（非算法创新）。把"黑盒直接给结论"变成"立论-反驳-合成-人工复核"的可审计链条，演示效果强。
6. **判例并入事实域**——发现 `dedup_articles` 按 `article_id` 去重对无此字段的判例会"永远不重复"后，改为按 `(doc_type, 主键)` 类型感知去重（`tools.py:145,172`）；并修复了"判例充数导致零法条放行研判"的空召回门禁 bug。**这类"读代码发现隐蔽 bug 并修复"的经历，比功能本身更让面试官认可。**
7. **全链路可观测**——每请求 `trace_id` 贯穿，审计落 `requests.jsonl`（含 PII 脱敏、滚动），`/mermaid` 端点实时导出图结构。企业级系统必备。
8. **工程洁净度**——相对路径锚点（`BASE_DIR` + `resolve_path`，零硬编码绝对路径）、三套环境（dev/test/prod）、SQLite 统一并发工厂、冷启动预热（`builder.py:154-172` 记录了实测踩坑）。

### 4.3 演示素材（面试现场加分）

- 命令行 `main.py --mock "业务员私刻公章对外签合同会有什么刑事风险"` 零依赖跑通全链路。
- 打开 Web 台，提问后能看到步骤条、**控辩对抗双栏卡**、HITL 复核卡、可溯源引用卡。
- `--render-mermaid` 直接导出图结构给面试官看。

---

## 5. 创新点诚实评估（是什么 / 不是什么）

### 5.1 它是什么：**系统级 / 工程级创新**

- 把「RAG + 多 Agent 编排 + 对抗推演 + 人工复核 + RBAC + 可观测」整合成一套**面向高风险领域（法律）的反幻觉生产系统**——单点技术都常见，但"**以事实域封闭为核心约束的完整闭环**"是组合创新，市面上大多数 demo 只做到"检索+生成"。
- 控辩对抗式推演是**流程创新**：不是新算法，是把"两造对抗"这个法律实务方法论工程化为可审计的 Agent 协作模式，且与 HITL 天然衔接。

### 5.2 它不是/边界（面试官深挖时要主动承认）

| 项 | 现状 | 怎么解释 |
|---|---|---|
| 不是算法创新 | 检索用成熟技术栈（bge/BM25/RRF/rerank），无自研模型 | 定位是"工程化落地"，价值在系统设计而非论文 |
| 不是多模型 | 控辩同一模型人格化（可选 `ADVERSARIAL_MODEL` 切不同模型） | 成本决策 + 可复现性，架构已支持替换 |
| 数据规模有限 | 507 法条 + 2505 判例（CAIL2018 子集） | 全量约 10 万条（`data/raw/filtered_ext_all.jsonl`），流水线支持扩容 |
| 校验以规则为主 | 程序化校验是正则/字面匹配 + 语义复核 | 明确声明边界，不假装是"语义理解全自动" |
| 服务层非生产级 | stdlib ThreadingHTTPServer 而非 ASGI | 自述为"零依赖演示优先"，架构可平移到 FastAPI/uvicorn |

### 5.3 一句话结论

> **不存在"研究级"创新（没有新模型/新算法），但存在扎实的"系统级"创新**——把反幻觉约束、多 Agent 对抗、真实人工复核、权限审计做成一个可运行、可降级、可审计的闭环。面试时主打「反幻觉架构 + HITL + 踩坑修复史」，坦诚边界，比吹"多模型智能体"可信得多。

---

## 6. 面试官高频追问与应答

**Q1：为什么用 LangGraph 而不是直接写 Python 流程 / LangChain？**
A：需要的是**图结构能力**：条件路由（5 个闸门）、有界回环（重试/校验）、interrupt 挂起恢复、checkpointer 持久化、流式事件。这些手写流程要重复造轮子且易失控；LangGraph 把"状态机+记忆+可恢复"标准化了。LangChain 偏"链式工具调用"，不适合这种带裁决关系的复杂拓扑。

**Q2：控辩对抗真的有意义吗？会不会只是浪费 token？**
A：价值不在对抗本身，在于**暴露分歧**：对抗能逼出法条时效冲突、证据缺口、定性分歧，这些作为"焦点"注入研判，让结论有据可查；且成本可控（每段独立 try/except 降级，失败退化为无对抗增强，幂等不重复烧钱）。

**Q3：怎么保证模型不编造法条？**
A：三层：① 检索层——只从 Chroma/BM25 召回，模型看不到库外文本；② 生成层——prompt 强制"只能引用给定事实域，不得自行补充条文"；③ 校验层——`analyze` 程序化剔除引用列表里不在 `retrieved_articles` 的条目（伪造引用直接删），`validate` 再语义复核，引用真实性 C1 + 一致性 C2 + 漏引 C5 全部通过才放行。

**Q4：HITL 怎么实现的？和普通"弹窗确认"有什么区别？**
A：`human_review` 节点调用 LangGraph 的 `interrupt(payload)`，**线程真正挂起**、State 存进 SqliteSaver；人工在 Web 台选择"通过/要求修改/退回"后，前端调 `/query/resume`，后端 `Command(resume=...)` 从**同一 thread_id 的检查点继续**——进程重启也能恢复，这是"可恢复的暂停"，不是前端 UI 层的一次性确认。

**Q5：RBAC 在哪三层生效？** A：工具层（MCP `infra.py` 按角色校验调用权限）、路由层（`legal_staff` 提文书意图被降级为分析，`rbac.py:41-75`）、HTTP 层（写接口 `_require` 强校验 WRITE 权限，`server.py:109,235`）。复核操作还要求 AUDIT 权限。

**Q6：评测数据是怎么来的，可信吗？**
A：来自 `app/eval/retrieval_eval` 以 JuDGE 判决书 `all.json` 的 `Law Articles` 为 gold 跑出的法条集合召回率，可复现（`.venv/Scripts/python.exe -m app.eval.run_eval --eval retrieval`）。提升手段已落地：判例并入事实域（应用类问题新增可溯源依据）+ 可继续调 rerank 阈值/分块粒度。具体数值以最新一次评测报告为准（旧报告已清空，重跑评测即重新生成 `data/eval/eval_report.json`）。**主动暴露并解释评测方法，比避而不谈更可信。**

**Q7：这个项目最大的坑/收获是什么？**
A：两个真实的：① HITL 引入后导出路径变化导致 6 条测试断言失效——说明"图结构变了，测试必须跟着拓扑走"，借此建立了拓扑级断言；② 判例合并进事实域时发现 `dedup_articles` 只按 `article_id` 去重会让判例无限累积，以及"判例充数导致零法条放行研判"的门禁失效——都是**合并前读全所有消费者**才堵住的。

---

*本文件随代码演进维护；涉及的具体行号以 `docs/ARCHITECTURE.md` 与源码为准。*
