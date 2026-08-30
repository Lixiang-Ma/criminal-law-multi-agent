# -*- coding: utf-8 -*-
"""
L2 · analyze 节点 —— 法律研判 Agent

【职责边界】基于 retrieved_articles 做定性分析，产出结构化研判结论。
输入事实域封闭：不得引入检索结果之外的任何法条。

【本节点最重要的一段代码是"程序化引用核验"】
LLM 输出 legal_basis 后，立刻用 tools.verify_citations() 逐条比对 article_id
是否真实存在于本轮召回集合中。伪造的引用会被【当场剔除】并记入 warnings。

为什么不等校验 Agent 来管：
  · 引用真伪是可以用代码确定性判定的事情，交给 LLM 判定是能力错配；
  · 让模型自己校验自己的输出存在同源偏差——它编造时的"自信"会延续到校验环节；
  · 提前剔除能让下游文书 Agent 拿到干净输入，避免错误被放大传播。
校验 Agent 则专注于代码判不了的语义问题（结论与依据是否真的匹配、是否越权断言）。
两道闸门职责互补，不是重复劳动。
"""
from __future__ import annotations

from typing import Any, Dict

import config
from app.graph import llm, prompts, scenarios, tools
from app.graph.agents.base import node, usage_patch
from app.graph.state import GraphState

_VALID_RISK = set(config.RISK_LEVELS)


@node("analyze", critical=True)
def analyze_node(state: GraphState) -> Dict[str, Any]:
    articles = tools.law_articles(state.get("retrieved_articles") or [])
    if not articles:
        # 无【法条】事实域时绝不允许研判——判例只是扩面，绝不能替代法条依据
        return {
            "degraded": True,
            "degrade_reason": "无召回法条，拒绝在无依据情况下做法律研判",
            "warnings": ["analyze 因事实域（法条）为空而跳过"],
        }

    # 阶段5：按业务场景选择研判提示词（咨询 / 研判 / 通用）
    effective_scenario = scenarios.resolve_scenario(
        state.get("scenario"), state.get("intent"),
        state.get("doc_type"), state.get("user_query"),
    )
    system_prompt = scenarios.get_analyze_system(effective_scenario)

    data, usage = llm.chat_json(
        system_prompt,
        prompts.build_analysis_user(state),
        temperature=config.LLM_TEMPERATURE_ANALYZE,
        max_tokens=config.LLM_MAX_TOKENS_ANALYZE,
        tag="analysis",
        required_keys=["candidate_charges", "legal_basis"],
    )

    warnings: list[str] = []

    # ---------- 程序化引用核验：伪造引用当场剔除 ----------
    valid_basis, fake = tools.verify_citations(data.get("legal_basis") or [], articles)
    if fake:
        warnings.append(
            f"研判引用了 {len(fake)} 条不存在于本轮召回集的法条，已剔除：{fake[:5]}"
        )
    data["legal_basis"] = valid_basis

    # 候选罪名里的 article_id 同样要核验
    known = tools.known_article_ids(articles)
    charges = []
    for c in (data.get("candidate_charges") or []):
        if not isinstance(c, dict):
            continue
        if c.get("article_id") and c["article_id"] not in known:
            warnings.append(f"候选罪名「{c.get('charge')}」绑定的条号不在召回集，已标注存疑")
            c["conclusion"] = "依现有信息无法认定"
            c["reasoning"] = f"（系统标注：原引用 {c.get('article_id')} 不在本轮法条依据内）" \
                             + str(c.get("reasoning", ""))
            c["article_id"] = ""
        charges.append(c)
    data["candidate_charges"] = charges

    # 依据被清空后，结论不可信，强制降级为"无法认定"
    if not valid_basis:
        warnings.append("研判结论无任何有效法条依据，已整体标记为不可采信")
        data["uncertainties"] = (data.get("uncertainties") or []) + [
            "本次研判未能绑定有效法条依据，结论仅供参考，不得作为决策基础"
        ]

    # ---------- 风险等级归一 ----------
    risk = data.get("risk_level")
    if risk not in _VALID_RISK:
        risk = "medium"
        warnings.append(f"风险等级取值非法（{data.get('risk_level')}），已归一为 medium")
        data["risk_level"] = risk

    # ---------- 转人工判定 ----------
    # 【为什么这里要写 need_human_review】
    # 高风险研判（可能涉及自由刑、单位犯罪、重大合规风险）不应由模型独自出口。
    # 该标记会被下游 human_review 节点消费，触发真正的 interrupt() 暂停链路，
    # 而不是像改造前那样只在答案末尾加一行"建议人工复核"的免责声明。
    #   RISK_HUMAN_REVIEW        —— 业务侧总开关：高风险是否需要人复核
    #   HITL_REVIEW_ON_HIGH_RISK —— HITL 侧开关：需要复核时是否走到 human_review
    # 两个开关任一关闭，都退回"仅文字警示"的旧行为，不影响链路可用性。
    need_review = bool(
        risk == "high"
        and config.RISK_HUMAN_REVIEW
        and getattr(config, "HITL_REVIEW_ON_HIGH_RISK", True)
    )

    # 依据被全部剔除（研判无有效法条支撑）同样必须转人工——
    # 这种输出对使用者的危害比"答不上来"更大，不能静默放行。
    if not valid_basis:
        need_review = True

    patch: Dict[str, Any] = {
        "analysis": data,
        "risk_level": risk,
        "need_human_review": need_review,
        **usage_patch(usage),
    }
    if warnings:
        patch["warnings"] = warnings
    return patch
