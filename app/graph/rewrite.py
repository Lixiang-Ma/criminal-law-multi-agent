# -*- coding: utf-8 -*-
"""
L2 · 多轮查询改写 Agent

【为什么需要单独一步】
多轮对话里用户常省略主语或用代词："那单位犯此罪怎么罚？""上面的行为构成什么罪？"
如果把这种"半截话"直接送进向量/BM25 检索，召回必然漂移——
因为检索器只认字面，不认对话上下文。本模块在检索规划【之前】把追问改写成
一条脱离上下文也能独立理解的检索 query，从根上解决"上下文缺失导致召回不准"。

【设计要点】
1. 与检索规划器解耦：改写只管"召回准不准"，工具选择/参数构造交给检索规划器，
   各司其职，也便于单独开关与评测。
2. 受 USE_QUERY_REWRITE 控制：关闭、或无历史、或本轮已自包含时，原样返回，零开销。
3. 确定性优先：温度取 0（见 config.QUERY_REWRITE_TEMPERATURE），改写不容许引入新歧义。
4. 失败不阻断：LLM 出错时降级为沿用原文，并记 warning——召回可能略差，但链路不能断。
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import config
from app.graph import llm, prompts


def rewrite_query(
    query: str,
    history: Optional[List[Dict[str, str]]] = None,
    trace_id: str = "",
) -> Tuple[str, Dict[str, int]]:
    """
    把多轮问题改写为独立检索 query。

    返回 (rewritten_query, usage)。
    - 关闭开关 / 无历史 / query 为空 → 直接返回原文（usage 为空）。
    - 改写失败（LLMError）→ 返回原文 + 空 usage（调用方负责记 warning）。
    """
    query = (query or "").strip()
    hist = history or []

    if not config.USE_QUERY_REWRITE or not hist or not query:
        return query, {}

    try:
        data, usage = llm.chat_json(
            prompts.REWRITE_SYSTEM,
            prompts.build_rewrite_user(query, hist),
            temperature=config.QUERY_REWRITE_TEMPERATURE,
            max_tokens=config.QUERY_REWRITE_MAX_TOKENS,
            tag="rewrite",
            required_keys=["rewritten_query"],
        )
    except llm.LLMError as e:
        # 降级：沿用原文，让检索链路继续。调用方可据此记 warning。
        return query, {}

    rw = (data.get("rewritten_query") or query).strip()
    return rw or query, usage
