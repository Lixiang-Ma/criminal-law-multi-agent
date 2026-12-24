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

from typing import Any, Dict, Iterable, List, Tuple

import config
from app.graph import citations, llm, prompts, scenarios, tools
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
    # 【但正文已经写过就不补】模型习惯把存疑事项写进"声明与保留"章节却留空该字段，
    # 若不看正文就补回，字段有了、章节里也有一份 → 渲染时逐字重复（线上已复现：
    # 8 项存疑事项在文中出现两遍，被 C6 判结构冗余）。补回必须以"正文确实没写"为前提。
    if not data.get("reserved_matters") and analysis.get("uncertainties"):
        if _has_section(data, ("存疑", "保留")):
            warnings.append("存疑事项已写在正文章节中，未重复回填到 reserved_matters")
        else:
            data["reserved_matters"] = list(analysis["uncertainties"])
            warnings.append("文书遗漏了存疑事项，已从研判结论强制补回")

    # ---------- 正文条号清洗（与 validate 的 C1 同一基线） ----------
    # 【为什么文书必须单独洗一遍】
    # validate 是"文书优先"：state["document"] 一旦存在，C1 扫的就是文书正文，
    # 研判结论根本不参与判定。所以 analyze 出口洗得再干净，也挡不住 draft 在转写时
    # 自行补进来的条号（模型喜欢自行补罪名、补法条）——那是最常见的二次幻觉入口。
    # 用同一份基线清洗，才能保证"draft 出口"与"C1 判定"口径闭合。
    known_nos = citations.known_article_numbers(state.get("retrieved_articles") or [])
    if known_nos:
        data, removed = citations.sanitize_document(data, state.get("retrieved_articles") or [])
        if removed:
            warnings.append(
                f"文书正文引用了 {len(set(removed))} 个不在本轮召回集的条号，"
                f"已就地剔除：{sorted(set(removed))}"
            )
    else:
        # 与 analyze 同护栏：解析不出条号基线时绝不清洗，否则会把文书里所有「第X条」删空
        warnings.append(
            "本轮召回未能解析出条号基线，已跳过文书正文条号清洗（宁可不删，不可误删合法引用）"
        )

    # ---------- 渲染为可直接阅读的纯文本 ----------
    data["content"] = _render(data, state)

    patch: Dict[str, Any] = {"document": data, **usage_patch(usage)}
    if warnings:
        patch["warnings"] = warnings
    return patch


def _has_section(doc: Any, keywords: Iterable[str]) -> bool:
    """
    正文（sections）里是否已有覆盖该主题的区块。

    同时检查 heading 与正文内的 markdown 子标题——模型常把整块内容塞进同一个
    section，只看 heading 会漏判。脏结构（非 dict / 非字符串）一律按"没有"处理，
    宁可多渲染一节，也不要因为解析失败而吞掉必须有内容。
    """
    if not isinstance(doc, dict):
        return False
    kws = tuple(keywords or ())
    if not kws:
        return False
    for sec in (doc.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        heading = str(sec.get("heading") or "")
        if any(k in heading for k in kws):
            return True
        body = sec.get("content")
        if not isinstance(body, str):
            continue
        for line in body.splitlines():
            s = line.strip()
            if s.startswith("#") and any(k in s for k in kws):
                return True
    return False


def _render(doc: Dict[str, Any], state: GraphState) -> str:
    """
    把结构化文书渲染成完整文本，附引用清单与免责声明。

    【为什么追加前要先查重】
    risk_statement / reserved_matters / citations 三个字段的内容，模型常常已经写进了
    正文的"四、风险提示""六、声明与保留"等章节。无条件追加会让同一段文字在文末
    再出现一遍，被校验判为结构冗余（线上实测：95/100 的那一处 minor 就是这么来的）。
    因此正文已覆盖的主题不再重复渲染；正文缺失时才由系统补上。
    """
    lines: List[str] = [f"# {doc.get('title', '法律意见书')}", ""]

    for sec in (doc.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        lines.append(f"## {sec.get('heading', '')}")
        lines.append(str(sec.get("content", "")).strip())
        lines.append("")

    if doc.get("risk_statement") and not _has_section(doc, ("风险",)):
        lines += ["## 风险提示", str(doc["risk_statement"]).strip(), ""]

    if doc.get("reserved_matters") and not _has_section(doc, ("存疑", "保留")):
        lines.append("## 保留与存疑事项")
        lines += [f"{i}. {m}" for i, m in enumerate(doc["reserved_matters"], 1)]
        lines.append("")

    # 法律依据带条文原文，是文书的溯源依据：正文里只有条号引用、没有独立依据清单时
    # 才追加（sections 里已设独立"法律依据"章节 → 不重复）
    if doc.get("citations") and not _has_section(doc, ("法律依据", "法律根据")):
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
