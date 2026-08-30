# -*- coding: utf-8 -*-
"""
L2 · 条件分支与质量闸门

【设计原则：判定与路由分离】
  · 闸门节点（*_gate）负责"做判断"——评估质量、递增重试计数、写入 route_decision，
    这些动作会留在 State 与 timeline 里，可审计、可回放。
  · 条件边函数只负责"读结果"——一行 state["route_decision"]，不含任何业务逻辑。

为什么不把判断直接写进条件边函数：
LangGraph 的条件边函数【不能修改 State】，只能返回一个字符串。
如果把判断写在那里，重试计数就无处递增，只能塞进业务节点，
导致"重试逻辑"散落在业务代码里。更要命的是条件边的判断过程不落痕迹，
线上出现"为什么走了这个分支"的问题时无从查起——法律系统里这是不可接受的。
"""
from __future__ import annotations

from typing import Any, Dict

import config
from app.graph.agents.base import node
from app.graph.state import GraphState


# ==========================================================================
# 1. intake 之后
# ==========================================================================
def after_intake(state: GraphState) -> str:
    return "fallback" if state.get("degraded") else "router"


# ==========================================================================
# 2. router 之后
# ==========================================================================
def after_router(state: GraphState) -> str:
    if state.get("degraded"):
        return "fallback"
    if state.get("intent") == "unknown":
        return "fallback"
    return "retrieve"                     # 三类业务意图都必须先检索，事实域优先


# ==========================================================================
# 3. 检索质量闸门
# ==========================================================================
@node("retrieval_gate")
def retrieval_gate(state: GraphState) -> Dict[str, Any]:
    """
    评估检索质量，决定：继续 / 重试 / 兜底。

    两类需要重试的情况：
      · 完全无召回 —— 显然要换策略再试
      · 低置信召回 —— 命中了但首条得分低于阈值，说明可能是"勉强凑数"的结果，
        让下游拿着它做研判很危险。这类问题在纯向量检索里非常常见：
        任何 query 都能返回 top-5，哪怕全都不相关。
    """
    # 空召回闸门只看【法条】：判例只是扩面，不能让"零法条"误判为"已召回"而放行无依据研判
    articles = [a for a in (state.get("retrieved_articles") or []) if a.get("doc_type") != "判例"]
    conf = state.get("retrieval_confidence", 0.0)
    retry = state.get("retrieval_retry", 0)
    intent = state.get("intent")

    empty = len(articles) < config.RETRIEVAL_MIN_RESULTS
    low_conf = (not empty) and conf < config.RETRIEVAL_MIN_SCORE

    if empty or low_conf:
        if retry < config.RETRIEVAL_MAX_RETRY:
            why = "无召回结果" if empty else f"置信度过低({conf:.3f} < {config.RETRIEVAL_MIN_SCORE})"
            return {
                "route_decision": "retry",
                "retrieval_retry": retry + 1,
                "warnings": [f"检索质量闸门：{why}，触发第 {retry + 1} 轮放宽重试"],
            }
        if empty:
            # 重试耗尽仍无结果 —— 绝不允许在零依据下研判
            return {
                "route_decision": "fallback",
                "degraded": True,
                "degrade_reason": f"检索重试 {retry} 轮后仍无召回结果",
            }
        # 有结果但置信度低：放行，同时打上标记让下游更审慎
        return {
            "route_decision": "finalize" if intent == "retrieval" else "analyze",
            "warnings": [f"检索置信度偏低({conf:.3f})但重试已耗尽，结论需谨慎采信"],
            "need_human_review": True,
        }

    # 检索类意图无需研判，直接出法条原文——这是最快也最准的路径
    return {"route_decision": "finalize" if intent == "retrieval" else "analyze"}


def after_retrieval_gate(state: GraphState) -> str:
    d = state.get("route_decision", "fallback")
    return {"retry": "retrieve", "analyze": "analyze",
            "finalize": "finalize", "fallback": "fallback"}.get(d, "fallback")


# ==========================================================================
# 4. analyze 之后（研判 → 文书 or 直接校验）
# ==========================================================================
def after_analyze(state: GraphState) -> str:
    """
    【要求2 的核心条件分支】：咨询类直接进校验，文书类先进生成节点。
    """
    if state.get("degraded") or not state.get("analysis"):
        return "fallback"
    return "draft" if state.get("intent") == "drafting" else "validate"


# ==========================================================================
# 5. 校验闸门
# ==========================================================================
@node("validation_gate")
def validation_gate(state: GraphState) -> Dict[str, Any]:
    """
    评估校验结果，决定：放行 / 回环重生成 / 兜底。

    回环目标的选择很讲究：
      文书类回到 draft（研判本身已通过，只是转写出了问题，重跑研判是浪费）；
      咨询类回到 analyze。
    但若问题出在研判本身（引用不实是研判环节的错），文书类也必须回到 analyze，
    否则 draft 拿着同样有问题的 analysis 重写一遍，结果不会变——
    这是回环最容易设计错的地方：**必须回到问题真正的产生处**。
    """
    report = state.get("validation_report") or {}
    passed = state.get("validation_passed", False)
    retry = state.get("validation_retry", 0)

    if passed:
        return {"route_decision": "finalize"}

    if retry >= config.VALIDATION_MAX_RETRY:
        # 回环耗尽：仍然输出内容，但由 finalize 打上"未通过"警示并转人工。
        # 直接 fallback 会丢掉已有的研判成果，对用户价值更低。
        return {
            "route_decision": "finalize",
            "need_human_review": True,
            "warnings": [f"校验回环已达上限({retry})，带警示输出并转人工复核"],
        }

    issues = report.get("issues") or []
    # 判断问题根源：引用类问题（C1/C2/C3）属于研判环节，必须回到 analyze
    root_in_analysis = any(i.get("check") in ("C1", "C2", "C3", "C4") for i in issues)
    target = "analyze" if (root_in_analysis or state.get("intent") != "drafting") else "draft"

    return {
        "route_decision": target,
        "validation_retry": retry + 1,
        # 清掉旧产物，避免模型看到旧文书后"改一点点"而非真正重写
        "document": None if target == "analyze" else state.get("document"),
        "warnings": [f"校验未通过(得分 {report.get('score')})，"
                     f"回环至 {target} 重生成（第 {retry + 1} 次）"],
    }


def after_validation_gate(state: GraphState) -> str:
    d = state.get("route_decision", "finalize")
    return {"finalize": "finalize", "analyze": "analyze",
            "draft": "draft", "fallback": "fallback"}.get(d, "finalize")


# ==========================================================================
# 6. 人工复核之后（revise 回流 / approve·reject 重渲染 / 直通 END）
# ==========================================================================
def after_human_review(state: GraphState) -> str:
    """
    复核闸门之后的路由（判定与路由分离：本函数只读取 human_review_action）：
      · 未触发复核（直通 / 尚未恢复）  → END，避免对已出报告重复 finalize
      · revise 且未达修改上限          → analyze，带着 human_feedback 重生成
      · approve / reject / 达修改上限  → finalize，把复核结论渲染进最终答案
    """
    action = state.get("human_review_action")
    if action is None:
        return "END"
    if action == "revise" and (state.get("revise_count", 0) or 0) <= config.HITL_MAX_REVISE_ROUNDS:
        return "analyze"
    return "finalize"


def after_finalize(state: GraphState) -> str:
    """
    finalize 之后的路由：
      · 修改回环中（revision_active）     → 再次中断等人复核重生成结果
      · 初次产出且尚未复核（action 为 None）→ 正常中断等人（HITL）
      · 已给出 approve/reject 决议         → END，收口
    """
    if state.get("revision_active"):
        return "human_review"
    if state.get("human_review_action") is None:
        return "human_review"
    return "END"
