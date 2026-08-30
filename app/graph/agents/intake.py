# -*- coding: utf-8 -*-
"""
L2 · intake 节点 —— 入口规范化

职责边界刻意收得很窄：只做"清洗与初始化"，不做任何语义理解。
把脏输入挡在这里，后面所有节点就可以假定 State 是干净的，
不必各自写一遍空值判断——这是分层的价值。
"""
from __future__ import annotations

from typing import Any, Dict

import config
from app.graph.agents.base import node
from app.graph.state import GraphState

# 明显越权/无关的输入，直接在入口拦截，不浪费 LLM 调用
_MAX_QUERY_CHARS = 2000


@node("intake")
def intake_node(state: GraphState) -> Dict[str, Any]:
    q = (state.get("user_query") or "").strip()

    patch: Dict[str, Any] = {
        "disclaimer": config.LEGAL_DISCLAIMER,
        # 计数器显式归零：支持同一 session 复用 State 时不带入上一轮的重试次数
        "retrieval_retry": 0,
        "validation_retry": 0,
        "llm_failures": 0,
        "validation_passed": False,
        "degraded": False,
    }

    if not q:
        return {
            **patch,
            "intent": "unknown",
            "route_reason": "用户输入为空",
            "degraded": True,
            "degrade_reason": "空输入",
            "warnings": ["用户输入为空，已直接进入兜底"],
        }

    if len(q) > _MAX_QUERY_CHARS:
        patch["user_query"] = q[:_MAX_QUERY_CHARS]
        patch["warnings"] = [f"输入超长（{len(q)} 字），已截断至 {_MAX_QUERY_CHARS} 字"]
    else:
        patch["user_query"] = q

    # 历史对话只保留最近若干轮，避免 token 无谓膨胀。
    # 12 条消息 = 6 轮（每轮含 user + assistant 各一条），按“条”截断、按“轮”理解。
    history = state.get("chat_history") or []
    if len(history) > 12:
        patch["chat_history"] = history[-12:]
        patch.setdefault("warnings", []).append("历史对话过长，仅保留最近 12 条消息（6 轮对话）")

    return patch
