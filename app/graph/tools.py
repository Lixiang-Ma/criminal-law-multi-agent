# -*- coding: utf-8 -*-
"""
L2 → L3 · MCP 工具调用适配器

这是编排层访问底层能力的【唯一通道】。架构红线：
    Agent 节点禁止 import app.rag.*，取数一律经此适配器 → registry → MCP 工具。
好处是能力可替换（本地直调 / 远程 MCP Server 只需换这一层）、
调用可审计（每次调用都落到 state.tool_calls）。

本层的核心增值是【把 envelope 的 retryable 语义变成真实的重试行为】：
  retryable=True  → 指数退避后重试（网络抖动、限流、超时）
  retryable=False → 立即返回，不做无效重试（参数错、找不到）
阶段 2 在信封里埋的这个字段，到这里才真正兑现价值。
"""
from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, List, Optional, Tuple

import config
from app.mcp_server.registry import call_tool, list_tools  # noqa: F401  (list_tools 供上层自省)

# 工具调用的重试上限（与 LLM 重试分开计数，二者失败原因不同）
_TOOL_MAX_RETRY = 2
_TOOL_RETRY_BASE = 0.5


def invoke(
    tool: str,
    params: Dict[str, Any],
    trace_id: str = "",
    role: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    调用 MCP 工具。

    参数：
      role —— 【RBAC】发起本次调用的用户角色，来自 state["user_role"]，
              最终由认证层从 JWT 还原（Principal.role），**不可信输入不得进入此处**。
              以前本函数根本没有这个参数，工具层收到的 role 永远是 None，
              于是 check_permission 走"匿名放行 READ"分支，RBAC 全程空转。
              现在角色必须从 HTTP 认证 → service → state → 节点 → 本函数逐层传递，
              任何一环漏传都会在工具层被 PERMISSION_DENIED 挡住并留下审计记录。

    返回 (envelope, call_record)：
      envelope    —— 阶段 2 定义的标准信封，节点只需判断 ok
      call_record —— 审计记录，节点应把它 append 进 state.tool_calls
    本函数【不抛异常】，任何失败都以错误信封形式返回，
    保证 Graph 不会因为一次工具故障而整体崩溃。

    注意：PERMISSION_DENIED 是 retryable=False 的错误，不会触发无意义重试。
    """
    started = time.perf_counter()
    attempts = 0
    env: Dict[str, Any] = {}

    while attempts <= _TOOL_MAX_RETRY:
        attempts += 1
        env = call_tool(tool, params, role=role)
        if env.get("ok"):
            break
        error = env.get("error") or {}
        if not error.get("retryable"):
            break                                   # 不可重试，立即结束
        if attempts <= _TOOL_MAX_RETRY:
            time.sleep(_TOOL_RETRY_BASE * (2 ** (attempts - 1)))

    record = {
        "tool": tool,
        "params": _preview_params(params),
        "role": role or "anonymous",                # 审计必须能回答"谁调的"
        "ok": bool(env.get("ok")),
        "attempts": attempts,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "trace_id": (env.get("meta") or {}).get("trace_id", trace_id),
        "error_code": ((env.get("error") or {}).get("code") if not env.get("ok") else None),
    }
    return env, record


def extract_articles(env: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    从信封中抽出法条列表。
    三个工具的 data 结构不同，此处统一抹平，上层节点无需关心是哪个工具返回的：

      search_articles / filter_search → data.items: [article, ...]
      get_article_by_number           → data.article: {...}
                                        data.context: {hierarchy_path, prev[], next[]}

    注意 context 是【对象】而非数组（阶段 2 的实际契约），
    早期按数组遍历会拿到 dict 的键字符串，直接触发
    "'str' object is not a mapping" —— 这个坑已经踩过一次，故在此显式处理。
    """
    if not env.get("ok"):
        return []
    data = env.get("data") or {}

    if isinstance(data.get("items"), list):          # search_articles / filter_search
        return data["items"]

    out: List[Dict[str, Any]] = []
    if isinstance(data.get("article"), dict):        # get_article_by_number
        out.append(data["article"])

    ctx = data.get("context")
    if isinstance(ctx, dict):                        # 前后相邻条文，供理解语境
        for key in ("prev", "next"):
            for c in (ctx.get(key) or []):
                if isinstance(c, dict):
                    out.append({**c, "_is_context": True, "_ctx_pos": key})
    elif isinstance(ctx, list):                      # 容错：万一契约变成数组
        for c in ctx:
            if isinstance(c, dict):
                out.append({**c, "_is_context": True})
    return out


def _relevance_score(item: Dict[str, Any]) -> Optional[float]:
    """
    把条目上的 score 收敛成 [0,1] 的相关性分；无分（浏览模式）返回 None。

    【为什么这里还要再做一次兜底归一化】
    检索侧（app/rag/pipeline）已经统一过量纲，但本函数的输入并不总来自那里：
      · filter_search 的浏览模式、判例卡片、单元测试与 mock 信封都可能直接构造 item；
      · 一旦某个来源漏做归一化，这里若照单全收，就会重演"logit 被当成概率"的事故。
    所以归一化做成【幂等的】——已归一化的值原样通过，越界值按 logit 处理走 sigmoid，
    保证无论上游怎么变，输出到闸门的永远是 [0,1] 的数。
    """
    raw = item.get("score")
    if raw is None:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if v != v:                                       # NaN
        return None
    if v < 0.0 or v > 1.0:                           # 未归一化的原始分（多为 rerank logit）
        try:
            v = 1.0 / (1.0 + math.exp(-v))
        except OverflowError:
            v = 1.0 if v > 0 else 0.0
    return min(1.0, max(0.0, v))


def confidence_of(articles: List[Dict[str, Any]], env: Dict[str, Any]) -> float:
    """
    估算检索置信度（0~1），供质量闸门判断是否需要重试或降级。

    设计考量：精准定位命中即 1.0（条号匹配是确定性的，没有"可能不对"）；
    语义检索则以首条得分为主、命中数为辅——只有一条勉强命中时应当降低置信，
    避免下游 Agent 拿着单薄依据做出笃定结论。

    【量纲约定】首条得分必须是 [0,1] 的相关性分，才能与 RETRIEVAL_MIN_SCORE 比较。
    历史 bug：这里曾直接把 item["score"] 当概率用，而该字段在 rerank 开启时是
    交叉编码器原始输出、关闭时是 RRF 原始分（k=60 时约 0.016），与按 [0,1] 语义
    设定的 0.30 阈值完全不可比 → reranker 不可用时每个查询都被判成"低置信"，
    白白跑两轮放宽重试并最终强制转人工。现在：
      · 分数入参先过 _relevance_score 做幂等归一化；
      · 未走 rerank 时再乘 RETRIEVAL_NO_RERANK_DISCOUNT（排名信号 ≠ 相关性概率）。
    """
    if not articles:
        return 0.0
    tool = (env.get("meta") or {}).get("tool", "")
    if tool == "law.get_article_by_number":
        return 1.0

    top = _relevance_score(articles[0])
    if top is None:
        return 0.6                                   # 浏览模式无分数，给中性值

    # 仅当 rerank 真正生效时才把首条分当"相关性概率"用
    scale = articles[0].get("score_scale")
    if scale is None:
        scale = ((env.get("data") or {}).get("strategy") or {}).get("score_scale")
    if scale != "rerank":
        top *= max(0.0, min(1.0, getattr(config, "RETRIEVAL_NO_RERANK_DISCOUNT", 0.8)))

    # 命中数因子：1 条 0.85 权重，≥3 条满权重
    count_factor = min(1.0, 0.85 + 0.075 * (len(articles) - 1))
    return round(min(1.0, top * count_factor), 4)


def _source_id(item: Dict[str, Any]) -> str:
    """统一事实域条目主键：法条用 article_id，判例用 case_id，跨类型永不冲突。

    判例卡片没有 article_id，若直接用 article_id 去重会被当成「永远不重复」，
    导致重试轮次里判例无限累积。故必须按 (doc_type, 主键) 分桶。
    """
    dt = item.get("doc_type") or "法条"
    key = item.get("article_id") or item.get("case_id")
    if key:
        return f"{dt}::{key}"
    # 兜底：无显式主键（罕见，如相邻上下文条文）按内容哈希，保证跨轮次去重幂等
    try:
        return f"{dt}::h::{hash(json.dumps(item, sort_keys=True, ensure_ascii=False))}"
    except TypeError:
        return f"{dt}::{id(item)}"


def law_articles(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """从混合事实域中筛出【法条】条目（排除判例）。

    判例是知识扩面，不是法条依据。所有「是否有法条依据 / 法条计数 / 法条渲染」
    都必须走这里，绝不能把判例算进法条集合——否则会掩盖「零法条」事实、
    放行无法律依据的研判（本系统最核心的幻觉风险）。
    """
    return [a for a in (items or []) if a.get("doc_type") != "判例"]


def dedup_articles(articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按 (doc_type, 主键) 去重并保序。

    事实域现已同时容纳「法条」(article_id) 与「判例」(case_id)，
    必须按类型分桶去重：否则判例无 article_id 会被当成「永远不重复」而跨重试轮次
    累积重复，且法条与判例主键空间不同，绝不能混用同一 seen 集合。
    """
    seen = set()
    out = []
    for a in articles:
        sid = _source_id(a)
        if sid in seen:
            continue
        seen.add(sid)
        out.append(a)
    return out


def known_article_ids(articles: List[Dict[str, Any]]) -> set:
    """本轮事实域内的合法 article_id 集合——校验节点做引用真实性核验的基准。"""
    return {a.get("article_id") for a in articles if a.get("article_id")}


def verify_citations(
    citations: List[Dict[str, Any]],
    articles: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    【程序化引用核验】——不依赖 LLM 的确定性校验。

    这一步很关键：让模型自己校验自己是不可靠的（同源偏差），
    所以引用真实性这类可以用代码判定的事情，必须由代码判定。
    LLM 校验官只负责代码判不了的语义问题（结论与依据是否匹配、是否越权断言）。

    返回 (合法引用列表, 伪造条号列表)
    """
    known = known_article_ids(articles)
    by_ref = {a.get("article_ref"): a for a in articles}
    by_no = {a.get("article_no"): a for a in articles if a.get("article_no")}

    valid, fake = [], []
    for c in citations or []:
        if not isinstance(c, dict):
            continue
        aid = c.get("article_id")
        if aid in known:
            valid.append(c)
            continue
        # article_id 对不上时，退一步用 ref / no 兜底匹配（模型偶尔只写条号）
        hit = by_ref.get(c.get("article_ref")) or by_no.get(c.get("article_no"))
        if hit:
            valid.append({**c, "article_id": hit["article_id"]})
        else:
            fake.append(str(c.get("article_ref") or c.get("article_id") or c))
    return valid, fake


def build_traceable_citations(
    citations: List[Dict[str, Any]],
    articles: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    【溯源增强】把引用清单补上「条号 + 原文片段」，确保每条结论都能回溯到具体法条原文。

    法律场景的硬要求：每条结论对应具体法条编号，且能核对原文片段。
    上游（研判/文书）可能只给了 point 没给 snippet，这里以【本轮召回法条】为权威事实源，
    按 article_id 回填原文片段（截断到 MCP_SNIPPET_MAX_CHARS）；未命中则保留上游 snippet（若有）。
    按 (article_id 或 article_ref) 去重，保证引用清单不重复。
    """
    by_id = {a.get("article_id"): a for a in articles if a.get("article_id")}
    out: List[Dict[str, Any]] = []
    seen = set()
    for c in citations or []:
        if not isinstance(c, dict):
            continue
        aid = c.get("article_id")
        art = by_id.get(aid) or {}
        ref = c.get("article_ref") or art.get("article_ref")
        text = art.get("text") or c.get("snippet") or ""
        if not text:
            # 既不在本轮召回集、也无自带原文片段 → 无法溯源，丢弃（法律场景不呈现不可溯源引用）
            continue
        snippet = text[:config.MCP_SNIPPET_MAX_CHARS]
        key = aid or ref
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({
            "article_id": aid,
            "article_ref": ref,
            "point": c.get("point", ""),
            "snippet": snippet,
            "hierarchy_path": art.get("hierarchy_path", ""),
        })
    return out


def _preview_params(params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """入参落审计日志前做截断，避免长文本与潜在敏感信息大量落盘。"""
    if not params:
        return {}
    limit = config.MCP_LOG_PARAM_PREVIEW
    out = {}
    for k, v in params.items():
        out[k] = (v[:limit] + "…") if isinstance(v, str) and len(v) > limit else v
    return out
