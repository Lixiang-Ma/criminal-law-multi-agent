# -*- coding: utf-8 -*-
"""
L2 · human_review 节点 —— 真正的 Human-in-the-Loop 中断

【这个节点解决什么问题】
此前系统里的"人工复核"只是 finalize 里的一行文字：
    if state["need_human_review"]: parts.append("> 🔴 本结论已标记为需人工复核")
链路照跑不误、答案照发不误，人什么时候看、看没看、看完什么结论，
系统一无所知。这不是 HITL，是免责声明。

现在改为使用 LangGraph 的 `interrupt()` 真正**暂停执行**：
  1) 命中复核条件时，节点调用 interrupt(payload) 抛出 GraphInterrupt；
  2) Pregel 把当前 State 写入 checkpoint，`invoke()` 返回带 `__interrupt__` 的结果；
  3) 前端拿到待复核内容 + 复核理由，展示给执业律师；
  4) 律师提交意见后，用 `Command(resume=<意见>)` 以同一 thread_id 恢复；
  5) 本节点从头**重新执行**，此时 interrupt() 直接返回律师提交的值，
     写入 state.human_feedback，链路继续走到 finalize。

【关键前提】
  · 必须有 checkpointer（config.GRAPH_ENABLE_CHECKPOINT=True，默认 SqliteSaver），
    否则中断状态无处保存，恢复无从谈起。无 checkpointer 时本节点自动跳过中断。
  · 节点装饰器 base.node 必须放行 GraphBubbleUp 异常，否则中断会被当成故障吞掉
    （已在 base.py 中处理）。
  · interrupt() 会导致节点**整体重跑**，因此节点内不得有副作用（发邮件、写库）。
    本节点只读 State + 调 interrupt，满足该约束。

【触发条件】need_human_review 由这些地方置位：
  · retrieval_gate：重试耗尽但置信度仍偏低
  · validation_gate：校验回环耗尽仍未通过
  · analyze：风险等级 high（见 config.HITL_REVIEW_ON_HIGH_RISK）
  · fallback：系统降级无法作答
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from app.graph.agents.base import node
from app.graph.state import GraphState


def _interrupt_fn():
    """惰性取 interrupt，未安装 langgraph 时返回 None（本节点退化为直通）。"""
    try:
        from langgraph.types import interrupt
        return interrupt
    except ImportError:
        return None


def _review_reasons(state: GraphState) -> List[str]:
    """把"为什么要人复核"讲清楚——律师需要知道系统在担心什么，才知道重点看哪里。"""
    reasons: List[str] = []
    # 【为什么看 risk_declared 而不是 risk_level】
    # analyze 会把两者解耦：risk_declared 是模型原始判定（是否触及重罪，用于门控），
    # risk_level 是按结论确信度封顶后的展示值（"无法认定"时会被压到 medium）。
    # 复核理由讲的是"系统在担心什么"，必须看门控值——否则会出现人被 interrupt 叫停、
    # 却看不到任何理由。文案也相应改为"触及重罪"，不再写"风险等级为高"，
    # 以免与报告头部的 🟠中 自相矛盾。
    ana_risk = state.get("analysis") or {}
    declared = ana_risk.get("risk_declared") or state.get("risk_level")
    if declared == "high":
        reasons.append(
            f"研判触及重罪（法定刑上限高，模型原始判定为高）："
            f"{ana_risk.get('risk_reason') or '未说明'}"
        )

    rep = state.get("validation_report") or {}
    if rep and not state.get("validation_passed"):
        blocking = [i for i in (rep.get("issues") or [])
                    if i.get("level") in ("fatal", "major")]
        reasons.append(
            f"合规校验未通过（{rep.get('score', 0)}/100），"
            f"其中阻断级问题 {len(blocking)} 处：" +
            "；".join(str(i.get("problem", ""))[:60] for i in blocking[:3])
        )

    conf = state.get("retrieval_confidence")
    if conf is not None and conf < config.RETRIEVAL_MIN_SCORE:
        reasons.append(f"检索置信度偏低（{conf:.3f} < {config.RETRIEVAL_MIN_SCORE}），依据可能不充分")

    if state.get("degraded"):
        reasons.append(f"链路已降级：{state.get('degrade_reason', '未说明')}")

    if state.get("rbac_downgraded"):
        reasons.append(state.get("rbac_notice", "权限不足导致输出形态降级"))

    if not reasons:
        reasons.append("命中人工复核规则（未细分原因）")
    return reasons


def _draft_preview(state: GraphState) -> str:
    """给复核人看的待审内容摘要（截断，避免 SSE 单帧过大）。"""
    doc = state.get("document") or {}
    if doc.get("content"):
        return str(doc["content"])[:config.HITL_PREVIEW_CHARS]
    ana = state.get("analysis") or {}
    if ana:
        charges = "、".join(
            str(c.get("charge", "")) for c in (ana.get("candidate_charges") or [])
            if isinstance(c, dict)
        )
        return (f"【事实梳理】{str(ana.get('fact_summary', ''))[:300]}\n"
                f"【候选罪名】{charges or '无'}\n"
                # 风险理由放宽到 320 字：提示词要求它必须同时写明「法定刑上限」与
                # 「不代表本案已构成犯罪」两句，200 字会被截断成只留前半句，
                # 反而坐实"高等级 = 已认定构成"的误读。
                f"【风险】{ana.get('risk_level', '?')} - {str(ana.get('risk_reason', ''))[:320]}")
    arts = [a for a in (state.get("retrieved_articles") or []) if a.get("doc_type") != "判例"]
    return f"（无研判结论）本轮召回 {len(arts)} 条法条：" + "、".join(
        str(a.get("article_ref", "")) for a in arts[:8] if a.get("article_ref")
    )


@node("human_review")
def human_review_node(state: GraphState) -> Dict[str, Any]:
    """
    人工复核闸门。不需要复核时是一个零成本直通节点。

    返回补丁：
      human_feedback     复核人提交的意见（None 表示直接放行）
      human_review_done  已完成复核（避免同一 thread 二次中断）
      need_human_review  复核完成后清零；若复核人明确"打回"则保持为 True
    """
    if not state.get("need_human_review"):
        return {}
    if not config.HITL_ENABLED:
        return {}
    # 已复核过（恢复后重跑本节点、或多轮会话复用同一 thread）→ 不再中断
    if state.get("human_review_done"):
        return {}
    # 调用方明确表示不接受中断（批处理 / 评测 / 一次性 CLI）
    if not state.get("hitl_allowed"):
        return {}
    # 没有 checkpointer 就没有恢复能力，中断了也回不来 —— 宁可不中断
    if not config.GRAPH_ENABLE_CHECKPOINT:
        return {}

    interrupt = _interrupt_fn()
    if interrupt is None:
        return {}

    payload = {
        "kind": "human_review",
        "trace_id": state.get("trace_id", ""),
        "session_id": state.get("session_id", ""),
        "intent": state.get("intent"),
        "doc_type": state.get("doc_type"),
        "risk_level": state.get("risk_level"),
        "reasons": _review_reasons(state),
        "preview": _draft_preview(state),
        "citations": [
            {"article_ref": c.get("article_ref"), "point": c.get("point")}
            for c in (state.get("citations") or [])[:10]
        ],
        "validation": {
            "passed": state.get("validation_passed"),
            "score": (state.get("validation_report") or {}).get("score"),
        },
        "actions": ["approve", "revise", "reject"],
        "hint": "请执业律师复核：approve=认可并出具，revise=补充修改意见，reject=退回不予出具",
    }

    # ↓↓↓ 真正的暂停点。恢复前，本行之后的代码不会执行。 ↓↓↓
    decision = interrupt(payload)

    return _apply_decision(decision, state)


def _apply_decision(decision: Any, state: GraphState) -> Dict[str, Any]:
    """
    归一化复核结果。前端可能提交三种形态，都要能吃下：
      "同意出具"                                     → 纯文本意见
      {"action": "approve", "comment": "..."}       → 结构化
      None（直接恢复不填意见）                        → 视为放行
    """
    action, comment = "approve", ""
    if isinstance(decision, dict):
        action = str(decision.get("action") or "approve").lower()
        comment = str(decision.get("comment") or decision.get("feedback") or "")
    elif decision:
        comment = str(decision)

    if action not in ("approve", "revise", "reject"):
        action = "approve"

    label = {"approve": "已复核通过", "revise": "复核要求修改", "reject": "复核退回"}[action]
    feedback = f"[{label}] {comment}".strip()

    patch: Dict[str, Any] = {
        "human_feedback": feedback,
        "human_review_action": action,
        "human_review_done": True,
        # 仅「修改」处于待再复核状态才保留复核标记；approve/reject 已决，清除。
        "need_human_review": action == "revise",
        "warnings": [f"人工复核：{label}" + (f"——{comment[:100]}" if comment else "")],
    }

    # ---------- 修改回环控制（封顶防死循环） ----------
    cap = config.HITL_MAX_REVISE_ROUNDS
    prev = state.get("revise_count", 0) or 0
    if action == "revise":
        new_count = prev + 1
        will_loop = new_count <= cap
        patch["revise_count"] = new_count
        patch["revision_active"] = will_loop
        if will_loop:
            # 修改回环需要再次中断等人复核，必须把 human_review_done 复位，
            # 否则上一轮 resume 已置 True 会在此处被直通跳过，导致 analyze→finalize→
            # human_review 死循环（实测会触发 GRAPH_RECURSION_LIMIT）。
            patch["human_review_done"] = False
        else:
            # 达修改上限：不再自动重生成，保留上一版草稿并提示已达上限，
            # 由复核人手动判断出具或退回（不擅自改为 reject）。
            patch["warnings"] = patch["warnings"] + [
                f"人工复核：修改已达上限（{cap} 轮），本轮不再自动重生成，请据此手动决定出具/退回"
            ]
    else:
        patch["revise_count"] = prev
        patch["revision_active"] = False

    return patch
