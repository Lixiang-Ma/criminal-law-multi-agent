# -*- coding: utf-8 -*-
"""
L2 · 全局 Graph State 定义

设计三原则：
  1. 【只增不覆盖】errors / warnings / timeline 使用 reducer 累加，
     保留完整执行轨迹——法律系统出问题时必须能回溯"第几步、为什么"。
  2. 【业务与控制分离】重试计数器、降级标记独立成组，不污染业务字段语义。
  3. 【可复现】retrieval_strategy 记录实际生效的检索参数，
     任一次结论都能被原样重放，这是企业审计与责任界定的刚需。

State 在 LangGraph 中是"节点间唯一的通信总线"：节点只读需要的字段、
只写自己负责的字段，禁止跨职责改写（例如检索节点不得写 analysis）。
"""
from __future__ import annotations

import time
import uuid
from typing import Annotated, Any, Dict, List, Literal, Optional, TypedDict

# ==========================================================================
# Reducer：定义"同一字段被多次写入时如何合并"
# ==========================================================================


def append_list(left: Optional[List], right: Optional[List]) -> List:
    """列表累加。LangGraph 默认是覆盖，这里改为追加以保留全链路轨迹。"""
    if left is None:
        left = []
    if right is None:
        return left
    if not isinstance(right, list):
        right = [right]
    return left + right


def merge_cost(left: Optional[Dict], right: Optional[Dict]) -> Dict:
    """
    成本累加器：token 数与调用次数相加，而非后者覆盖前者。
    多 Agent 链路里 LLM 会被调用 3~5 次，必须累计才能算出单次请求真实成本。
    """
    base = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            "llm_calls": 0, "tool_calls": 0, "latency_ms": 0}
    out = dict(base)
    out.update(left or {})
    for k, v in (right or {}).items():
        if isinstance(v, (int, float)) and k in base:
            out[k] = out.get(k, 0) + v
        else:
            out[k] = v
    return out


# ==========================================================================
# 类型别名
# ==========================================================================
Intent = Literal["retrieval", "analysis", "drafting", "unknown"]
RiskLevel = Literal["high", "medium", "low"]


class GraphState(TypedDict, total=False):
    """全局状态。total=False 允许节点做增量返回（LangGraph 会自动 merge）。"""

    # ---------- 会话与追踪 ----------
    trace_id: str                        # 全链路追踪 ID，贯穿 Agent 与 MCP 工具日志
    session_id: str                      # 会话 ID（多轮对话的 checkpoint key，已按租户命名空间）
    tenant_id: str                       # 租户 ID（多租户隔离边界，审计与线程前缀均依赖它）
    user_id: str                         # 用户 ID
    user_role: str                       # RBAC 角色：lawyer / legal_staff / auditor

    # ---------- 输入 ----------
    user_query: str                      # 【要求1】用户原始问题，全链路只读不改
    chat_history: List[Dict[str, str]]   # 【要求1】对话历史 [{role, content}]
    case_facts: Optional[str]            # 案情描述（研判/文书场景补充）
    doc_type: Optional[str]              # 文书类型：defense_points / legal_opinion / compliance_plan（场景三）
    scenario: Optional[str]              # 业务场景：consultation / risk_assessment / document（阶段5）
    enterprise_profile: Optional[Dict]   # 企业主体信息（行业、规模、业务范围）

    # ---------- 路由产出 ----------
    intent: Intent                       # 意图分类
    route_reason: str                    # 判定理由（可解释性，法律场景硬要求）
    query_type_hint: str                 # 附加提示：precise_article / scope / general
    rbac_downgraded: bool                # 因权限不足被降级（如无 WRITE 权限时 drafting → analysis）
    rbac_notice: str                     # 降级说明，供前端明确提示用户"为什么没给文书"

    # ---------- 检索 Agent 产出 ----------
    rewritten_query: Optional[str]       # 【要求1】改写后的检索 query（指代消解后）
    retrieved_articles: List[Dict]       # 【要求1】召回事实域（含法条与判例），全链路唯一事实源
    case_precedents: List[Dict]         # 类案检索召回的相似判例卡片（知识扩面；已截断防文字过多）
    retrieval_confidence: float          # 0~1，由首条命中分与命中数综合得出
    retrieval_strategy: Dict             # 实际生效参数 {tool, top_k, hybrid, rerank, filters}
    tool_calls: Annotated[List[Dict], append_list]   # MCP 工具调用明细（审计用）

    # ---------- 控辩对抗 Agent 产出（创新旗舰） ----------
    prosecution_view: Optional[Dict]     # 控方观点（公诉视角）：定性/法条/证据链/量刑倾向
    defense_view: Optional[Dict]         # 辩方观点（辩护视角）：定性争议/证据缺口/罪轻理由/时效冲突
    adversarial_summary: Optional[Dict]  # 控辩合成：共识 / 核心分歧 / 给主研判的建议焦点
    # ----- 多轮辩论收敛元数据（A 改造新增） -----
    adversarial_rounds: int              # 实际进行的辩论轮次（合成裁判被调用的轮数）
    adversarial_divergence: float        # 最终分歧度（0=完全收敛，1=严重分歧；合成裁判给出）
    adversarial_transcript: Annotated[List[Dict], append_list]  # 全轮辩论轨迹 {round, role, view}，供审计/前端"对抗卡"

    # ---------- 研判 Agent 产出 ----------
    analysis: Optional[Dict]             # 【要求1】研判结论（结构化，见 prompts.py）
    risk_level: Optional[RiskLevel]      # 风险等级，驱动是否人工复核

    # ---------- 文书 Agent 产出 ----------
    document: Optional[Dict]             # 【要求1】{title, sections, content, citations}

    # ---------- 校验 Agent 产出 ----------
    validation_report: Optional[Dict]    # 【要求1】{passed, score, issues[], checked[]}
    validation_passed: bool              # 闸门结果，唯一有否决权的信号

    # ---------- 重试与异常控制 ----------
    retrieval_retry: int                 # 检索重试计数
    validation_retry: int                # 校验回环计数
    llm_failures: int                    # LLM 连续失败次数
    errors: Annotated[List[Dict], append_list]     # 累积错误 {node, code, message, ts}
    warnings: Annotated[List[str], append_list]    # 累积告警
    degraded: bool                       # 是否已降级（对上层透明）
    degrade_reason: str                  # 降级原因

    # ---------- 条件分支 ----------
    route_decision: str                  # 闸门节点写入的路由决策；条件边只负责读取，不做判断

    # ---------- 人工介入（HITL） ----------
    need_human_review: bool              # 命中复核规则；human_review 节点据此触发 interrupt()
    human_feedback: Optional[str]        # 复核人提交的意见（恢复时由 Command(resume=...) 注入）
    human_review_action: Optional[str]   # approve / revise / reject
    human_review_done: bool              # 本轮已完成复核，避免同一 thread 重复中断
    hitl_allowed: bool                       # 调用方是否接受中断（Web 端 True；批处理/评测 False）
    revise_count: int                        # 复核「修改」回流计数（封顶防死循环）
    revision_active: bool                   # 是否处于修改重生成回环中（驱动 finalize 后是否再次中断）

    # ---------- 输出 ----------
    final_answer: Optional[str]          # 最终答案（面向用户的完整文本）
    citations: List[Dict]                # 最终引用清单（溯源：条号+条文+层级路径）
    disclaimer: str                      # 兜底声明

    # ---------- 可观测 ----------
    timeline: Annotated[List[Dict], append_list]   # 【要求1】全链路耗时日志
    cost: Annotated[Dict, merge_cost]              # token 与调用次数累计
    started_at: float                    # 请求起始时间戳（perf_counter）


# ==========================================================================
# 工厂与工具函数
# ==========================================================================
def new_state(
    user_query: str,
    chat_history: Optional[List[Dict[str, str]]] = None,
    case_facts: Optional[str] = None,
    doc_type: Optional[str] = None,
    scenario: Optional[str] = None,
    session_id: str = "",
    tenant_id: str = "",
    user_id: str = "anonymous",
    user_role: str = "legal_staff",
    enterprise_profile: Optional[Dict] = None,
    hitl_allowed: bool = False,
) -> GraphState:
    """构造初始 State，所有计数器与累加字段都显式初始化，避免 None 判断散落各处。"""
    return {
        "trace_id": uuid.uuid4().hex[:16],
        "session_id": session_id or uuid.uuid4().hex[:12],
        "tenant_id": tenant_id,
        "user_id": user_id,
        "user_role": user_role,

        "user_query": (user_query or "").strip(),
        "chat_history": chat_history or [],
        "case_facts": case_facts,
        "doc_type": doc_type,
        "scenario": scenario,
        "enterprise_profile": enterprise_profile,

        "intent": "unknown",
        "route_reason": "",
        "query_type_hint": "general",
        "rbac_downgraded": False,
        "rbac_notice": "",

        "rewritten_query": None,
        "retrieved_articles": [],
        "case_precedents": [],
        "retrieval_confidence": 0.0,
        "retrieval_strategy": {},
        "tool_calls": [],

        "prosecution_view": None,
        "defense_view": None,
        "adversarial_summary": None,
        "adversarial_rounds": 0,
        "adversarial_divergence": 0.0,
        "adversarial_transcript": [],

        "analysis": None,
        "risk_level": None,
        "document": None,
        "validation_report": None,
        "validation_passed": False,

        "route_decision": "",
        "retrieval_retry": 0,
        "validation_retry": 0,
        "llm_failures": 0,
        "errors": [],
        "warnings": [],
        "degraded": False,
        "degrade_reason": "",

        "need_human_review": False,
        "human_feedback": None,
        "human_review_action": None,
        "human_review_done": False,
        "revise_count": 0,
        "revision_active": False,
        # 只有能承接中断的调用方（Web /query）才置 True；
        # 批处理 / 评测 / 一次性 CLI 置 False，链路照常跑完，仅保留文字警示。
        "hitl_allowed": hitl_allowed,

        "final_answer": None,
        "citations": [],
        "disclaimer": "",

        "timeline": [],
        "cost": {},
        "started_at": time.perf_counter(),
    }


def make_error(node: str, code: str, message: str, **extra) -> Dict[str, Any]:
    """标准化错误记录，与 MCP 错误码体系保持同构，便于统一检索排障。"""
    return {
        "node": node,
        "code": code,
        "message": str(message)[:500],
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        **extra,
    }


def make_timing(node: str, started: float, status: str = "ok", **extra) -> Dict[str, Any]:
    """标准化耗时记录。started 由 time.perf_counter() 提供。"""
    return {
        "node": node,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "status": status,
        **extra,
    }


def total_latency_ms(state: GraphState) -> int:
    """整链路真实耗时（含节点间开销），区别于各节点耗时之和。"""
    start = state.get("started_at")
    return int((time.perf_counter() - start) * 1000) if start else 0
