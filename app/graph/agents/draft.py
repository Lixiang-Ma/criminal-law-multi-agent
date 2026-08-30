# -*- coding: utf-8 -*-
"""
L2 · draft 节点 —— 文书生成 Agent

【职责边界】把已成型的研判结论转写为规范文书。是"转写者"不是"研判者"。
硬约束：引用范围【收窄】到 analysis.legal_basis，
比研判 Agent 的 retrieved_articles 更小——因为文书里出现一条
"研判环节没用上、却突然冒出来"的法条，几乎必然是幻觉。

critical=False：文书生成失败不该让整个请求失败。
降级方案是把研判结论直接呈现给用户——内容仍然有价值，只是没有公文外观。
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from app.graph import llm, prompts, scenarios, tools
from app.graph.agents.base import node, usage_patch
from app.graph.state import GraphState


@node("draft", critical=False)
def draft_node(state: GraphState) -> Dict[str, Any]:
    analysis = state.get("analysis")
    if not analysis:
        return {"warnings": ["draft 因缺少研判结论而跳过"]}

    # 阶段5：按文书类型选择结构化模板（辩护词要点 / 法律意见书 / 合规整改方案）
    system_prompt = scenarios.get_document_prompt(state.get("doc_type"))

    data, usage = llm.chat_json(
        system_prompt,
        prompts.build_draft_user(state),
        temperature=config.LLM_TEMPERATURE_DRAFT,
        max_tokens=config.LLM_MAX_TOKENS_DRAFT,
        tag="draft",
        required_keys=["title", "sections"],
    )

    warnings: List[str] = []

    # ---------- 引用范围收窄核验：只允许研判已确认的依据 ----------
    allowed_ids = {c.get("article_id") for c in (analysis.get("legal_basis") or [])
                   if c.get("article_id")}
    kept, dropped = [], []
    for c in (data.get("citations") or []):
        if isinstance(c, dict) and c.get("article_id") in allowed_ids:
            kept.append(c)
        else:
            dropped.append(str(c.get("article_ref") or c.get("article_id"))
                           if isinstance(c, dict) else str(c))
    if dropped:
        warnings.append(f"文书引入了研判环节之外的引用 {dropped[:5]}，已剔除")
    data["citations"] = kept or list(analysis.get("legal_basis") or [])

    # ---------- 保留事项不得被吞掉 ----------
    # 模型有"把文书写得更漂亮"的倾向，最常见的做法就是悄悄删掉存疑事项。
    # 法律文书里这恰恰是最不能少的部分，缺失时用研判结论强制补回。
    if not data.get("reserved_matters") and analysis.get("uncertainties"):
        data["reserved_matters"] = list(analysis["uncertainties"])
        warnings.append("文书遗漏了存疑事项，已从研判结论强制补回")

    # ---------- 渲染为可直接阅读的纯文本 ----------
    data["content"] = _render(data, state)

    patch: Dict[str, Any] = {"document": data, **usage_patch(usage)}
    if warnings:
        patch["warnings"] = warnings
    return patch


def _render(doc: Dict[str, Any], state: GraphState) -> str:
    """把结构化文书渲染成完整文本，附引用清单与免责声明。"""
    lines: List[str] = [f"# {doc.get('title', '法律意见书')}", ""]

    for sec in (doc.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        lines.append(f"## {sec.get('heading', '')}")
        lines.append(str(sec.get("content", "")).strip())
        lines.append("")

    if doc.get("risk_statement"):
        lines += ["## 风险提示", str(doc["risk_statement"]).strip(), ""]

    if doc.get("reserved_matters"):
        lines.append("## 保留与存疑事项")
        lines += [f"{i}. {m}" for i, m in enumerate(doc["reserved_matters"], 1)]
        lines.append("")

    if doc.get("citations"):
        lines.append("## 法律依据")
        # 把原文片段并入「法律依据」，使文书自带溯源能力，避免导出时再重复追加引用清单
        art_by_id = {a.get("article_id"): a for a in
                     (state.get("retrieved_articles") or []) if a.get("article_id")}
        for c in doc["citations"]:
            if isinstance(c, dict):
                lines.append(f"- 《中华人民共和国刑法》{c.get('article_ref', '')}"
                             f"（{c.get('article_id', '')}）：{c.get('point', '')}")
                art = art_by_id.get(c.get("article_id")) or {}
                if art.get("text"):
                    lines.append(f"  原文片段：{art['text'][:config.MCP_SNIPPET_MAX_CHARS]}")
        lines.append("")

    lines += ["---", config.LEGAL_DISCLAIMER]
    return "\n".join(lines)
