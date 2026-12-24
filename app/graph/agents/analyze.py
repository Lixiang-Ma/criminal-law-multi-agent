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

【引用核验的三个层次，缺一不可】
  1. legal_basis / candidate_charges 的 article_id —— 结构化主键比对；
  2. article_ref —— 必须以 article_id 反查事实域【重写】，不许模型自带；
  3. 自然语言正文（elements / reasoning / 量刑参考 / 建议 / 存疑 / 风险理由）
     —— 用与 validate 同一个 app.graph.citations 模块做条号级清洗。
只做第 1 层是本节点的历史缺陷：validate 的 C1 扫的是正文条号，于是出现
"analyze 判已剔除、validate 判编造"的自相矛盾，且回环重生成永远无法自愈。
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

import config
from app.graph import citations, llm, prompts, scenarios, tools
from app.graph.agents.base import node, usage_patch
from app.graph.state import GraphState

_VALID_RISK = set(config.RISK_LEVELS)

# 风险等级高低序，用于"取更保守者"
_RISK_ORDER = {"low": 0, "medium": 1, "high": 2}


def _reconcile_risk(data: Dict[str, Any], declared: str) -> Tuple[str, str]:
    """
    按候选罪名的结论确信度，给风险等级的【展示值】定一个天花板。

    返回 (封顶后的等级, 调整原因)；未触发封顶时原因为空串。

    规则（从最严格到最宽松）：
      · 无任何有效法条依据      → 封顶 medium（连依据都没有，谈不上"高暴露"）
      · 全部罪名「不构成」      → 封顶 low
      · 全部罪名「无法认定」    → 封顶 medium（这是用户反馈里最常见的自相矛盾场景）
      · 其余（含"可能构成"、混合结论）→ 沿用模型判定

    【只降不升】本函数永远只把等级往下压，绝不因为任何规则把 medium 抬成 high ——
    抬升等于替模型做入罪判断，那是绝不能由代码代劳的事。
    """
    if not isinstance(data, dict) or declared not in _RISK_ORDER:
        # 脏输入一律原样返回：判不了的事不做猜测性调整（与 citations 清洗同护栏）
        return declared, ""

    ceiling, why = "high", ""

    if not data.get("legal_basis"):
        ceiling, why = "medium", "本轮无有效法条依据"
    else:
        charges = [c for c in (data.get("candidate_charges") or [])
                   if isinstance(c, dict)]
        cons = [str(c.get("conclusion") or "") for c in charges]
        if cons and all("不构成" in x for x in cons):
            ceiling, why = "low", "全部候选罪名结论为「不构成」"
        elif cons and all("无法认定" in x for x in cons):
            ceiling, why = "medium", "全部候选罪名结论为「依现有信息无法认定」"

    d = _RISK_ORDER.get(declared, 1)
    c = _RISK_ORDER.get(ceiling, 1)
    return (declared, "") if d <= c else (ceiling, why)


@node("analyze", critical=True)
def analyze_node(state: GraphState) -> Dict[str, Any]:
    # 原始事实域（含判例）单独特一份：合法条号基线必须与 validate 的 C1 取【同一份输入】，
    # 否则又会出现"analyze 判合法、validate 判编造"的口径漂移。
    raw_articles = state.get("retrieved_articles") or []
    articles = tools.law_articles(raw_articles)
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

    # ---------- 引用口径统一：与 validate 共用同一套 RE_CITE / 合法条号基线 ----------
    known = citations.known_article_numbers(raw_articles or articles)
    by_id = {a.get("article_id"): a for a in articles if a.get("article_id")}
    by_ref = {a.get("article_ref"): a for a in articles}
    by_no: Dict[int, Dict[str, Any]] = {}
    for _a in articles:
        _n = citations.coerce_article_no(_a.get("article_no"))
        if _n:
            by_no.setdefault(_n, _a)

    # ① 已通过核验的 legal_basis：article_ref 一律以事实域为准重写，禁止模型自带
    for b in (data.get("legal_basis") or []):
        if isinstance(b, dict) and b.get("article_id") in by_id:
            b["article_ref"] = citations.canonical_ref(by_id[b["article_id"]])

    # ② 候选罪名：先修复绑定（id 优先，ref / 条号兜底），绑定不上的清空并标注存疑
    charges = []
    for c in (data.get("candidate_charges") or []):
        if not isinstance(c, dict):
            continue
        aid = c.get("article_id")
        hit = by_id.get(aid) if aid else None
        if hit is None:
            no, _variant = citations.parse_ref(c.get("article_ref"))
            hit = by_ref.get(c.get("article_ref")) or (by_no.get(no) if no else None)
        if hit is not None:
            c["article_id"] = hit.get("article_id", "")
            c["article_ref"] = citations.canonical_ref(hit)
        else:
            if aid or c.get("article_ref"):
                warnings.append(
                    f"候选罪名「{c.get('charge')}」绑定的条号不在召回集"
                    f"（原引用：{aid or c.get('article_ref')}），已标注存疑"
                )
                # 只把【主键】写进正文，绝不写条号：否则本段文字会在 ③ 之后
                # 被 validate 的 C1 再次扫到，等于自己把幻觉又塞回结论里
                note = (f"（系统标注：原引用 {aid} 不在本轮法条依据内）" if aid
                        else "（系统标注：原引用不在本轮法条依据内）")
                reasoning = str(c.get("reasoning", "") or "")
                # 校验回环会再次经过这里，避免把系统标注重复叠加成一长串
                if "系统标注：原引用" not in reasoning:
                    c["reasoning"] = note + reasoning
                c["conclusion"] = "依现有信息无法认定"
            # ref 必须一起清空：它会被 validate 的 C1 当作条号扫到
            c["article_id"] = ""
            c["article_ref"] = citations.REF_MISSING
        charges.append(c)
    data["candidate_charges"] = charges

    # ③ 自然语言正文条号清洗（fact_summary / elements / reasoning /
    #    量刑参考 / 合规建议 / 存疑事项 / 风险理由，以及模型自造的任何额外字段）
    if known:
        data, removed_nos = citations.sanitize_analysis(data, raw_articles or articles)
        if removed_nos:
            uniq = sorted(set(removed_nos))
            warnings.append(
                f"研判正文引用了 {len(uniq)} 个不在本轮召回集的条号，已就地剔除：{uniq}"
            )
    else:
        # 事实域解析不出条号基线时绝不清洗：否则会把整份研判里所有「第X条」一律删空
        warnings.append(
            "本轮召回法条未能解析出条号基线，已跳过正文条号清洗（宁可不删，不可误删合法引用）"
        )

    # 依据被清空后，结论不可信，强制降级为"无法认定"
    if not valid_basis:
        warnings.append("研判结论无任何有效法条依据，已整体标记为不可采信")
        data["uncertainties"] = (data.get("uncertainties") or []) + [
            "本次研判未能绑定有效法条依据，结论仅供参考，不得作为决策基础"
        ]

    # ---------- 风险等级：门控值（declared）与展示值（display）解耦 ----------
    # 【为什么要拆成两个值】
    # 提示词把 high 定义为"法定刑含十年以上、无期"，那是条文的静态属性，与本案是否
    # 查实无关。于是同一个 risk_level 被同时拿去做两件性质不同的事：
    #   · 门控：high → need_human_review → interrupt()（要的是"是否触及重罪"）
    #   · 展示：报告头部渲染 🔴高 / 🟠中 / 🟢低（要的是"本案暴露程度"）
    # 结果就是"结论：依现有信息无法认定"却顶着 🔴高 —— 阅读者会当成已认定构成犯罪。
    #
    # 处理方式：门控继续用模型原始判定 declared（保持高敏感度，触及重罪一律转人工），
    # 展示改用按结论确信度封顶后的 display。两个诉求各自得到满足，互不牺牲。
    declared = data.get("risk_level")
    if declared not in _VALID_RISK:
        warnings.append(f"风险等级取值非法（{data.get('risk_level')}），已归一为 medium")
        declared = "medium"

    display, why = _reconcile_risk(data, declared)
    data["risk_level"] = display
    # 原始判定随研判结论一起存，供 human_review 解释"为什么要停"（analysis 是自由 Dict，
    # 不需要改 state schema）。展示值已经在上面覆盖，这里绝不能反向写回 risk_level。
    data["risk_declared"] = declared
    if why:
        warnings.append(
            f"风险等级展示值 {declared} → {display}（{why}）；"
            f"人工复核仍按原始判定 {declared} 执行"
        )
    risk = display

    # ---------- 转人工判定 ----------
    # 【为什么这里要写 need_human_review】
    # 高风险研判（可能涉及自由刑、单位犯罪、重大合规风险）不应由模型独自出口。
    # 该标记会被下游 human_review 节点消费，触发真正的 interrupt() 暂停链路，
    # 而不是像改造前那样只在答案末尾加一行"建议人工复核"的免责声明。
    #   RISK_HUMAN_REVIEW        —— 业务侧总开关：高风险是否需要人复核
    #   HITL_REVIEW_ON_HIGH_RISK —— HITL 侧开关：需要复核时是否走到 human_review
    # 两个开关任一关闭，都退回"仅文字警示"的旧行为，不影响链路可用性。
    # 【门控用 declared 而非 display】"触及重罪"就该停下来给人看，哪怕结论是无法认定；
    # 封顶只影响报告怎么呈现，不影响要不要人把关。
    need_review = bool(
        declared == "high"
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
