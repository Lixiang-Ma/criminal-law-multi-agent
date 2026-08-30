# -*- coding: utf-8 -*-
"""
L2 · fallback 节点 —— 全局降级兜底

【核心设计取向：降级不等于放弃，而是"退到仍然可信的那一层"】

系统能力从高到低有三层可信度：
    ① LLM 生成的研判/文书  —— 有价值但有幻觉风险
    ② 检索到的法条原文      —— 零幻觉，100% 可信
    ③ 什么都没有            —— 只能道歉
绝大多数故障（LLM 超时、JSON 解析失败、校验不通过）只击穿了第 ① 层，
第 ② 层完好无损。此时把召回的法条原文直接呈现给用户，
用户依然能自己判断——这远比一句"服务暂时不可用"有价值。

所以本节点的逻辑是：**先看手里还剩什么，再决定给什么**，
而不是无差别地返回同一句道歉。
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from app.graph.agents.base import node
from app.graph.state import GraphState


@node("fallback")
def fallback_node(state: GraphState) -> Dict[str, Any]:
    # 兜底只看【法条】：判例不是法条依据，不能冒充"已检索到法条原文"呈现给用户
    law = [a for a in (state.get("retrieved_articles") or []) if a.get("doc_type") != "判例"]
    reason = state.get("degrade_reason") or "未知原因"
    errors = state.get("errors") or []

    parts: List[str] = []

    # ---------- 情形 1：连法条都没检索到 —— 只能拒答 ----------
    if not law:
        parts.append(config.FALLBACK_ANSWER)
        if errors:
            parts.append(f"\n（系统诊断：{errors[-1].get('code')} — "
                         f"{errors[-1].get('message', '')[:100]}）")
        return _finish(state, parts, [], "no_retrieval")

    # ---------- 情形 2：有法条但后续环节失败 —— 退到"只给法条" ----------
    parts.append(
        "⚠️ 本次未能完成完整的法律研判，但系统已为您检索到以下**相关法条原文**。\n"
        "以下内容直接取自《中华人民共和国刑法》知识库，未经模型改写，可放心作为查阅依据。"
    )
    parts.append("")
    for i, a in enumerate(law[:config.TOP_K], 1):
        parts.append(f"**{i}. 《中华人民共和国刑法》{a.get('article_ref', '')}**")
        if a.get("hierarchy_path"):
            parts.append(f"　　所属：{a['hierarchy_path']}")
        parts.append(f"　　{a.get('text', '')}")
        parts.append("")

    # 若研判已产出但卡在校验，把审慎部分（存疑事项、建议）保留下来
    ana = state.get("analysis") or {}
    if ana.get("uncertainties"):
        parts.append("**需进一步确认的事项：**")
        parts += [f"- {u}" for u in ana["uncertainties"][:5]]
        parts.append("")

    parts.append(f"（降级原因：{reason}。如需完整研判意见，请补充案情要素后重试。）")

    citations = [{"article_id": a.get("article_id"), "article_ref": a.get("article_ref"),
                  "point": "检索召回，未经研判"} for a in law[:config.TOP_K]]
    return _finish(state, parts, citations, "articles_only")


def _finish(state: GraphState, parts: List[str], citations: List[Dict],
            mode: str) -> Dict[str, Any]:
    answer = "\n".join(parts).rstrip() + "\n\n---\n" + config.LEGAL_DISCLAIMER
    return {
        "final_answer": answer,
        "citations": citations,
        "degraded": True,
        "need_human_review": True,       # 任何降级输出都建议人工复核
        "warnings": [f"已进入兜底输出（模式：{mode}）"],
    }
