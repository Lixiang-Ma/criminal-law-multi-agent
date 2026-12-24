# -*- coding: utf-8 -*-
"""
L2 · retrieve 节点 —— 法条检索 Agent

【职责边界】只负责"把法条找出来"，绝不做法律判断。
本节点产出的 retrieved_articles 是全链路唯一的事实域（含法条与判例），
后续研判/文书/校验都只能在这个集合内活动。判例仅作知识扩面，不是法条依据。

【三条检索路径】
  1. 精确条号 → law.get_article_by_number（规则直达，不耗 LLM，确定性最高）
  2. 范围限定 / 语义查询 → LLM 规划出 tool + params，再调 MCP
  3. 规划失败 → 规则兜底：原文直接走 law.search_articles

【重试的关键设计：重试必须换策略】
同样的参数重试三次只会得到同样的空结果，纯属浪费。
所以第 2 轮起强制"放宽"：丢掉过滤条件、扩大 top_k、改用用户原文
（因为低召回也可能是改写改坏了）。这条经验在检索系统里普适。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import config
from app.graph import llm, prompts, tools, rewrite
from app.graph.agents.base import call_llm_json, merge_usage, node, usage_patch
from app.graph.agents.router import RE_ARTICLE_NO, article_no_raw
from app.graph.state import GraphState
from app.mcp_server.numeral import cn_to_int
from app.observability.logging import get_logger

RE_VARIANT = re.compile(r"条(之[一二三四五六七八九十]+)")
_logger = get_logger("graph.retrieve")


def _plan_by_rule(state: GraphState) -> Dict[str, Any]:
    """规则规划：只在能确定时使用，返回 {tool, params, rewritten_query, reason}。"""
    q = state.get("user_query", "")

    if state.get("query_type_hint") == "precise_article":
        m = RE_ARTICLE_NO.search(q)
        if m:
            # 条号原文取两个分支中非空的捕获组（见 router.RE_ARTICLE_NO 注释）
            raw = article_no_raw(q)
            no = int(raw) if (raw and raw.isdigit()) else cn_to_int(raw or "")
            if no:
                # 变体（"之一"）只在【条号匹配片段内】查找：
                # 旧写法对整条 query 做 search，长句里任何一处出现"条之X"都会被
                # 当成这条法条的变体，导致条号正确而变体张冠李戴。
                vm = RE_VARIANT.search(m.group(0))
                return {
                    "tool": "law.get_article_by_number",
                    "params": {"article_no": no, "variant": vm.group(1) if vm else "",
                               "with_context": True, "context_size": 1},
                    "rewritten_query": q,
                    "reason": f"规则规划：识别到明确条号 {no}",
                }

    return {
        "tool": "law.search_articles",
        "params": {"query": q, "top_k": config.TOP_K},
        "rewritten_query": q,
        "reason": "规则兜底：语义混合检索",
    }


def _plan_by_llm(
    state: GraphState, rewritten_query_override: str = None
) -> tuple[Optional[Dict[str, Any]], Dict[str, int], Optional[str]]:
    """LLM 规划：做工具选择 + 参数构造。

    返回 (plan_or_None, usage, error)。plan 为 None 表示 LLM 失败，调用方走规则兜底。

    注意：多轮 query 改写已由专用 rewrite 模块在规划前完成，这里直接用改写后的 query，
    不再二次改写（避免重复 LLM 调用与改写漂移）。rewritten_query_override 即改写结果。
    """
    plan_state = state
    if rewritten_query_override:
        plan_state = {**state, "user_query": rewritten_query_override}
    data, usage, err = call_llm_json(
        prompts.RETRIEVAL_SYSTEM,
        prompts.build_retrieval_user(plan_state),
        tag="retrieval",
        temperature=config.LLM_TEMPERATURE_ROUTER,
        max_tokens=config.LLM_MAX_TOKENS_ROUTER,
        required_keys=["rewritten_query"],
    )
    if err:
        return None, {}, err
    tool = data.get("tool") or "law.search_articles"
    if tool not in ("law.search_articles", "law.get_article_by_number", "law.filter_search"):
        tool = "law.search_articles"

    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    # 优先采用改写模块产出的独立 query，保证实际检索与改写一致
    rq = (rewritten_query_override or data.get("rewritten_query") or state.get("user_query", "")).strip()

    # LLM 给的 params 未必完整，这里补齐必填项，避免因缺参被 Schema 挡回
    if tool == "law.search_articles":
        params.setdefault("query", rq)
        params.setdefault("top_k", config.TOP_K)
    elif tool == "law.filter_search":
        params.setdefault("query", rq)
        params.setdefault("top_k", config.TOP_K)
        if not any(params.get(k) for k in ("book", "chapter", "section")):
            tool, params = "law.search_articles", {"query": rq, "top_k": config.TOP_K}

    return {"tool": tool, "params": params, "rewritten_query": rq,
            "reason": f"LLM 规划：{data.get('reason', '')}"}, usage, None


def _widen(plan: Dict[str, Any], state: GraphState) -> Dict[str, Any]:
    """重试放宽策略：丢过滤、扩 top_k、回退到用户原文。"""
    return {
        "tool": "law.search_articles",
        "params": {
            "query": state.get("user_query", ""),      # 用原文，防止是改写改坏了
            "top_k": config.RETRIEVAL_WIDEN_TOP_K,
            "use_hybrid": True,
            "use_rerank": config.USE_RERANK,
        },
        "rewritten_query": plan.get("rewritten_query"),
        "reason": f"第 {state.get('retrieval_retry', 0) + 1} 轮重试：放宽为无过滤全域检索",
    }


@node("retrieve", critical=True)
def retrieve_node(state: GraphState) -> Dict[str, Any]:
    if state.get("degraded"):
        return {}

    retry = state.get("retrieval_retry", 0)
    trace_id = state.get("trace_id", "")
    # 【RBAC】调用身份来自认证层还原的 Principal.role，经 service → state 传到这里，
    # 再由 tools.invoke 透传给工具层做权限判定。任何一次工具调用都必须带上它，
    # 否则工具层按匿名处理 → PERMISSION_DENIED（生产配置下）。
    role = state.get("user_role") or None
    usage: Dict[str, int] = {}
    llm_calls = 0
    patch: Dict[str, Any] = {}

    base_query = state.get("user_query", "")
    history = state.get("chat_history") or []
    precise = state.get("query_type_hint") == "precise_article"

    # ---------- 0. 多轮查询改写（阶段4） ----------
    # 仅在：非重试、非精确条号、存在历史对话、且开关开启时，把追问改写为独立检索 query。
    # 改写失败不阻断——降级沿用原文并记 warning，召回可能略差但链路不能断。
    rewritten_query = base_query
    if not retry and not precise and history and config.USE_QUERY_REWRITE:
        try:
            rewritten_query, ru = rewrite.rewrite_query(base_query, history, trace_id)
            usage = merge_usage(usage, ru)
            llm_calls += 1
        except llm.LLMError as e:
            patch["warnings"] = (patch.get("warnings", []) +
                                 [f"查询改写 LLM 失败，沿用原文：{e}"])
            rewritten_query = base_query

    # 规划阶段看到的 user_query 统一为改写后的 query，保证工具选择与改写一致
    plan_state = {**state, "user_query": rewritten_query}

    # ---------- 1. 规划 ----------
    if retry > 0:
        plan = _widen(_plan_by_rule(plan_state), plan_state)
    elif precise:
        plan = _plan_by_rule(plan_state)                    # 条号直达，不耗 LLM
    else:
        plan, pu, perr = _plan_by_llm(plan_state, rewritten_query_override=rewritten_query)
        if perr:
            plan = _plan_by_rule(plan_state)
            patch["warnings"] = (patch.get("warnings", []) +
                                 [f"检索规划 LLM 失败，已用规则兜底：{perr}"])
            patch["llm_failures"] = state.get("llm_failures", 0) + 1
        else:
            usage = merge_usage(usage, pu)
            llm_calls += 1

    # ---------- 2. 调用 MCP 工具 ----------
    env, record = tools.invoke(plan["tool"], plan["params"], trace_id, role=role)
    articles = tools.extract_articles(env)
    call_records: List[Dict] = [record]

    # 权限不足是确定性失败，重试无意义：直接降级并给出可读原因，
    # 避免用户看到一句含糊的"检索失败"。
    if not env.get("ok") and (env.get("error") or {}).get("code") == "PERMISSION_DENIED":
        return {
            **patch,
            "degraded": True,
            "degrade_reason": f"当前角色（{role or '未登录'}）无权调用检索工具 {plan['tool']}",
            "tool_calls": call_records,
            "warnings": (patch.get("warnings", []) + ["RBAC 拒绝：权限不足，请联系管理员调整角色"]),
        }

    # ---------- 3. 精确定位落空时自动改走语义检索 ----------
    # 用户写的条号可能不存在（如"第999条"），此时不该直接判失败，
    # 而应退化为语义检索——用户真正想问的往往是内容而非条号本身。
    if (not articles and plan["tool"] == "law.get_article_by_number"):
        fb_params = {"query": state.get("user_query", ""), "top_k": config.TOP_K}
        env2, rec2 = tools.invoke("law.search_articles", fb_params, trace_id, role=role)
        call_records.append(rec2)
        fb_articles = tools.extract_articles(env2)
        if fb_articles:
            articles, env = fb_articles, env2
            plan = {**plan, "tool": "law.search_articles", "params": fb_params,
                    "reason": plan["reason"] + " → 条号未命中，自动降级为语义检索"}
            patch["warnings"] = (patch.get("warnings", []) +
                                 ["指定条号未命中，已自动改用语义检索"])

    # ---------- 4. 与历史结果合并去重（重试轮次的补召回） ----------
    merged = tools.dedup_articles((state.get("retrieved_articles") or []) + articles)
    confidence = tools.confidence_of(articles, env)

    # ---------- 5. 类案检索（知识扩面，并入事实域） ----------
    # 与法条检索并行独立；未建库 / 无命中时优雅降级（NOT_FOUND 信封 → ok=False → 跳过），
    # 绝不因类案检索失败而中断主链路。判例卡片已截断，不会污染下游上下文。
    # 关键闸门：判例检索仅对「有行为事实可匹配」的意图生效——
    #   · analysis / drafting：用户描述了行为/后果，类案同判才有意义；
    #   · retrieval（纯查条文，如"第234条是什么"）：无行为描述，召回必为噪声/错判例，故跳过。
    # 抓到的判例打 doc_type="判例" 标签后并入 retrieved_articles（法条优先、判例补充，
    # 既不丢扩面、也不稀释法条召回排序）；case_precedents 保留为派生镜像供文书/附录渲染。
    intent = state.get("intent") or "unknown"
    case_intents = ("analysis", "drafting")
    raw_cases: List[Dict[str, Any]] = []
    if config.CASE_SEARCH_ENABLED and intent in case_intents:
        try:
            penv, prec = tools.invoke(
                "case.search_precedents",
                {"query": rewritten_query or base_query, "top_k": config.CASE_TOP_K},
                trace_id,
                role=role,
            )
            if penv.get("ok"):
                raw_cases = (penv.get("data") or {}).get("items", []) or []
                call_records.append(prec)
            else:
                code = (penv.get("error") or {}).get("code")
                if code not in ("NOT_FOUND",):
                    patch.setdefault("warnings", []).append(f"类案检索降级：{code}")
        except Exception as e:  # noqa: BLE001 — 兜底：任何意外都不应拖垮主链路
            _logger.warning("类案检索异常已跳过: %s", e, exc_info=True)
            patch.setdefault("warnings", []).append(f"类案检索异常已跳过：{e}")

    # ---------- 6. 判例并入事实域（法条优先，判例补充） ----------
    # 法条已去重（merged），判例追加在后：保证法条召回排序不被判例稀释，
    # 同时让应用类问题第一次有「法条 + 判例」同一事实域可用。
    tagged_cases = [dict(c, doc_type="判例") for c in raw_cases]
    merged_full = tools.dedup_articles(merged + tagged_cases)
    precedents = [a for a in merged_full if a.get("doc_type") == "判例"]

    patch.update({
        "rewritten_query": plan.get("rewritten_query"),
        "retrieved_articles": merged_full,
        "case_precedents": precedents,
        "retrieval_confidence": max(confidence, state.get("retrieval_confidence", 0.0)),
        "retrieval_strategy": {
            "tool": plan["tool"],
            "params": plan["params"],
            "reason": plan["reason"],
            "round": retry + 1,
            "merged_precedents": len(tagged_cases),
            # 记录实际生效的全局开关，保证结果可原样重放（企业审计刚需）
            "effective": {"use_hybrid": config.USE_HYBRID, "use_rerank": config.USE_RERANK,
                          "use_query_rewrite": config.USE_QUERY_REWRITE,
                          "rrf_k": config.RRF_K, "rerank_candidates": config.RERANK_CANDIDATES,
                          "rerank_min_score": config.RERANK_MIN_SCORE,
                          "context_completion": config.USE_CONTEXT_COMPLETION},
        },
        "tool_calls": call_records,
        **usage_patch(usage or {}, llm_calls=llm_calls, tool_calls=len(call_records)),
    })

    if not merged:
        err = (env.get("error") or {})
        patch["warnings"] = (patch.get("warnings", []) +
                             [f"检索无结果（{err.get('code', 'EMPTY')}）"])
    return patch
