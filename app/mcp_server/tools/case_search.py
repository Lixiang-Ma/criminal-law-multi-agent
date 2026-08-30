# -*- coding: utf-8 -*-
"""
MCP 工具 4 · case.search_precedents —— 类案检索（知识扩面）

复用 app.rag.case_retriever 的混合检索内核（向量 + BM25 + RRF + 重排），
返回精简判例卡片：case_id / 罪名 / 关联法条 / 刑期 / 罚金 / 判决摘要。
判决书全文不进结果，摘要已被截断到 CASE_JUDGMENT_SNIPPET，从结果层杜绝"文字过多"。
"""
from __future__ import annotations

from typing import Any, Dict

import config
from app.mcp_server.envelope import ErrorCode, ToolError
from app.mcp_server.infra import tool_endpoint
from app.mcp_server.schemas import CASE_SEARCH, validate_params
from app.rag import case_retriever

_TOOL = CASE_SEARCH["name"]


@tool_endpoint(_TOOL, timeout=config.MCP_RERANK_TIMEOUT, permission="READ")
def search_precedents(**raw) -> Dict[str, Any]:
    p = validate_params(raw, CASE_SEARCH["inputSchema"], _TOOL)

    query = p["query"].strip()
    if not query:
        raise ToolError(ErrorCode.INVALID_PARAM, "query 不能为空白字符", {"field": "query"})

    result = case_retriever.hybrid_search_cases(
        query=query,
        top_k=p.get("top_k", config.CASE_TOP_K),
        use_rerank=p.get("use_rerank"),
        snippet_chars=p.get("snippet_chars"),
    )

    items = result["items"]

    # 可选罪名字段过滤（子串匹配，大小写不敏感）
    ct = (p.get("crime_type") or "").strip()
    if ct:
        items = [it for it in items if ct.lower() in (it.get("crime_type") or "").lower()]

    if not items:
        raise ToolError(
            ErrorCode.NOT_FOUND,
            "未检索到相似判例，建议改用更具体的案情描述",
            {"query": query[:100], "crime_type": ct},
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
