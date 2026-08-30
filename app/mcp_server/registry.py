# -*- coding: utf-8 -*-
"""
L3 · 工具注册表 —— MCP Server 与 LangGraph 的共同入口

设计要点：**工具实现不依赖 mcp SDK**。
  - 未安装 mcp 时：LangGraph 可通过 call_tool() 进程内直调，零额外开销、便于调试与单测；
  - 安装 mcp 后：server.py 作为薄适配层把同一批函数暴露为标准 MCP Server。
两条路径共用同一份实现与 Schema，【不存在双份逻辑漂移】的风险。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

import config
from app.mcp_server.envelope import ErrorCode, err
from app.mcp_server.schemas import CASE_SEARCH, FILTER_SEARCH, GET_ARTICLE, SEARCH_ARTICLES
from app.mcp_server.tools.case_search import search_precedents
from app.mcp_server.tools.filter_search import filter_search
from app.mcp_server.tools.get_article import get_article_by_number
from app.mcp_server.tools.search_articles import search_articles

# 工具名 → (可调用对象, Schema)
REGISTRY: Dict[str, Dict[str, Any]] = {
    SEARCH_ARTICLES["name"]: {"fn": search_articles, "schema": SEARCH_ARTICLES},
    GET_ARTICLE["name"]: {"fn": get_article_by_number, "schema": GET_ARTICLE},
    FILTER_SEARCH["name"]: {"fn": filter_search, "schema": FILTER_SEARCH},
    CASE_SEARCH["name"]: {"fn": search_precedents, "schema": CASE_SEARCH},
}


def list_tools() -> List[Dict[str, Any]]:
    """返回 MCP 标准工具清单（tools/list 响应体）。"""
    return [
        {
            "name": s["schema"]["name"],
            "title": s["schema"]["title"],
            "description": s["schema"]["description"],
            "inputSchema": s["schema"]["inputSchema"],
            "annotations": {
                "readOnlyHint": s["schema"]["permission"] == "READ",
                "idempotentHint": s["schema"]["idempotent"],
                "version": config.MCP_TOOL_VERSION,
            },
        }
        for s in REGISTRY.values()
    ]


def get_tool(name: str) -> Callable:
    entry = REGISTRY.get(name)
    return entry["fn"] if entry else None


def call_tool(
    name: str,
    params: Dict[str, Any] = None,
    role: str = None,
) -> Dict[str, Any]:
    """
    统一调用入口，永远返回标准信封（含未知工具名的情况）。
    LangGraph 节点直接用它取数，无需感知 MCP 传输细节。

    role —— 调用方身份（RBAC）。显式形参而非藏在 params 里，
    是为了让"谁在调用"成为调用契约的一部分：漏传就是漏传，
    在 tool_endpoint 里会被 check_permission 直接拒绝，
    而不是像以前那样悄悄按匿名放行。
    调用方若已把 role 塞进 params（兼容旧写法），以显式形参优先。
    """
    fn = get_tool(name)
    if fn is None:
        return err(
            ErrorCode.INVALID_PARAM,
            f"未注册的工具: {name}",
            name, details={"available": list(REGISTRY.keys())},
        )
    call_params = dict(params or {})
    if role is not None:
        call_params["role"] = role
    return fn(**call_params)
