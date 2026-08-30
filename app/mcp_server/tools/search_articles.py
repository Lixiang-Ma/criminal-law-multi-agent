# -*- coding: utf-8 -*-
"""
MCP 工具 1 · law.search_articles —— 法条混合检索

管线：向量召回 + BM25 召回 → RRF 融合 → 交叉编码器重排 → TOP_K
全部参数取自 config.py，底层直接复用既有 data/vector/chroma_db 集合，不重建任何数据。
"""
from __future__ import annotations

from typing import Any, Dict

import config
from app.mcp_server.envelope import ErrorCode, ToolError
from app.mcp_server.infra import tool_endpoint
from app.mcp_server.schemas import SEARCH_ARTICLES, validate_params
from app.rag import retriever, store

_TOOL = SEARCH_ARTICLES["name"]


@tool_endpoint(_TOOL, timeout=config.MCP_RERANK_TIMEOUT, permission="READ")
def search_articles(**raw) -> Dict[str, Any]:
    p = validate_params(raw, SEARCH_ARTICLES["inputSchema"], _TOOL)

    query = p["query"].strip()
    if not query:
        raise ToolError(ErrorCode.INVALID_PARAM, "query 不能为空白字符", {"field": "query"})

    filters = {k: v for k, v in (p.get("filters") or {}).items() if v}
    if filters:
        _validate_filters(filters)

    result = retriever.hybrid_search(
        query=query,
        top_k=p.get("top_k", config.TOP_K),
        filters=filters or None,
        use_hybrid=p.get("use_hybrid"),
        use_rerank=p.get("use_rerank"),
        snippet_chars=p.get("snippet_chars"),
    )

    items = result["items"]
    if not items:
        raise ToolError(
            ErrorCode.NOT_FOUND,
            "未检索到相关法条，建议改用更具体的法律术语或放宽 filters 限定",
            {"query": query[:100], "filters": filters},
        )

    if not p.get("include_scores"):
        for it in items:
            it.pop("scores", None)

    return {
        "query": query,
        "total": len(items),
        "items": items,
        "strategy": result["strategy"],
        "degraded": result["degraded"],
        "timings_ms": result["timings_ms"],
    }


def _validate_filters(filters: Dict[str, str]) -> None:
    """过滤条件必须真实存在于语料中，否则直接报参数错，避免静默返回空集。"""
    for level in ("编", "章", "节"):
        v = filters.get(level)
        if not v:
            continue
        valid = store.list_hierarchy_values(level)
        if v not in valid:
            raise ToolError(
                ErrorCode.INVALID_PARAM,
                f"filters.{level} 取值 '{v}' 在刑法层级中不存在",
                {"level": level, "candidates": valid[:10], "total_candidates": len(valid)},
            )
