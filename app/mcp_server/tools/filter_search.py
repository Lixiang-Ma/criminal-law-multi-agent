# -*- coding: utf-8 -*-
"""
MCP 工具 3 · law.filter_search —— 条件过滤定向检索

两种工作模式（由是否传 query 自动切换）：
  A. 【浏览模式】不传 query：按条号顺序返回限定范围内的全部法条，支持 offset 分页。
     面向"分则第五章有哪些条文"这类目录式查询。
  B. 【定向语义模式】传 query：在限定范围内跑混合检索管线并按相关度排序。
     面向"贪污贿赂罪里跟数额有关的条款"这类范围内找重点的需求。

章/节名支持【模糊包含匹配】——法务不必记住完整章节全称（如"侵犯财产罪"
可匹配到正式名称），解析出的候选会原样回显在 resolved_filters 中，保证可追溯。
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from app.mcp_server.envelope import ErrorCode, ToolError
from app.mcp_server.infra import tool_endpoint
from app.mcp_server.numeral import cn_to_int
from app.mcp_server.schemas import FILTER_SEARCH, validate_params
from app.rag import retriever, store

_TOOL = FILTER_SEARCH["name"]
_LEVEL_MAP = {"book": "编", "chapter": "章", "section": "节"}


@tool_endpoint(_TOOL, timeout=config.MCP_RERANK_TIMEOUT, permission="READ")
def filter_search(**raw) -> Dict[str, Any]:
    p = validate_params(raw, FILTER_SEARCH["inputSchema"], _TOOL)

    # ---------- 1) 解析层级条件（模糊 → 精确） ----------
    filters: Dict[str, Any] = {}
    resolved: Dict[str, Any] = {}
    for arg, level in _LEVEL_MAP.items():
        raw_val = (p.get(arg) or "").strip()
        if not raw_val:
            continue
        matched = _resolve_level(level, raw_val)
        if not matched:
            raise ToolError(
                ErrorCode.INVALID_PARAM,
                f"{arg}='{raw_val}' 未匹配到任何刑法{level}",
                {
                    "level": level,
                    "input": raw_val,
                    "candidates": store.list_hierarchy_values(level)[:15],
                },
            )
        filters[level] = matched if len(matched) > 1 else matched[0]
        resolved[level] = matched

    if not filters:
        raise ToolError(
            ErrorCode.INVALID_PARAM, "book / chapter / section 至少需提供一项", {}
        )

    snippet = p.get("snippet_chars", config.MCP_SNIPPET_MAX_CHARS)
    keyword = (p.get("keyword") or "").strip()
    top_k = p.get("top_k", config.TOP_K)
    query = (p.get("query") or "").strip()

    # ---------- 2A) 定向语义模式 ----------
    if query:
        result = retriever.hybrid_search(
            query=query, top_k=top_k, filters=filters, snippet_chars=snippet
        )
        items = result["items"]
        if keyword:
            items = [it for it in items if keyword in it["text"]]
        if not items:
            raise ToolError(
                ErrorCode.NOT_FOUND,
                "限定范围内未检索到匹配法条，建议放宽范围或去掉 keyword",
                {"filters": resolved, "keyword": keyword},
            )
        return {
            "mode": "semantic",
            "query": query,
            "resolved_filters": resolved,
            "keyword": keyword or None,
            "total": len(items),
            "items": items,
            "strategy": result["strategy"],
            "degraded": result["degraded"],
            "timings_ms": result["timings_ms"],
        }

    # ---------- 2B) 浏览模式 ----------
    pool = [
        c for c in store.get_chunks()
        if all(retriever._match(c.get(k, ""), v) for k, v in filters.items())
    ]
    if keyword:
        pool = [c for c in pool if keyword in c.get("text", "")]
    if not pool:
        raise ToolError(
            ErrorCode.NOT_FOUND,
            "限定范围内无法条",
            {"filters": resolved, "keyword": keyword},
        )

    pool.sort(key=lambda c: (cn_to_int(c.get("条号", "")) or 0, c.get("变体", "")))
    offset = p.get("offset", 0)
    page = pool[offset: offset + top_k]

    items: List[Dict[str, Any]] = []
    for rank, c in enumerate(page, start=offset + 1):
        it = store.to_article_dict(c, snippet)
        it["rank"] = rank
        it["match_source"] = "filter"
        items.append(it)

    return {
        "mode": "browse",
        "query": None,
        "resolved_filters": resolved,
        "keyword": keyword or None,
        "total": len(pool),          # 范围内总数
        "returned": len(items),
        "offset": offset,
        "has_more": offset + len(items) < len(pool),
        "items": items,
    }


def _resolve_level(level: str, value: str) -> List[str]:
    """精确命中优先；否则退化为双向包含的模糊匹配。"""
    values = store.list_hierarchy_values(level)
    if value in values:
        return [value]
    return [v for v in values if value in v or v in value]
