# -*- coding: utf-8 -*-
"""
MCP 工具 2 · law.get_article_by_number —— 法条精准定位

不走向量检索：条号是【结构化主键】，直接走内存索引 O(1) 命中，
比语义检索更快（毫秒级）、更准（无召回不确定性）。

关键点：Chroma/语料中的 条号 是中文数字（"二百三十四"），
用户输入是 "第234条"，必须经 numeral 归一化后再匹配。
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from app.mcp_server.envelope import ErrorCode, ToolError
from app.mcp_server.infra import tool_endpoint
from app.mcp_server.numeral import int_to_cn, parse_article_ref
from app.mcp_server.schemas import GET_ARTICLE, validate_params
from app.rag import store

_TOOL = GET_ARTICLE["name"]


@tool_endpoint(_TOOL, timeout=config.MCP_TOOL_TIMEOUT, permission="READ")
def get_article_by_number(**raw) -> Dict[str, Any]:
    p = validate_params(raw, GET_ARTICLE["inputSchema"], _TOOL)

    # ---------- 1) 解析并归一化条号 ----------
    if p.get("article_ref"):
        number, variant = parse_article_ref(p["article_ref"])
        if p.get("variant"):          # 显式 variant 优先级更高
            variant = p["variant"]
        source = p["article_ref"]
    else:
        number, variant = p.get("article_no"), p.get("variant", "")
        source = f"第{number}条{variant}"

    if number is None:
        raise ToolError(
            ErrorCode.INVALID_PARAM,
            f"无法从 '{source}' 中解析出条号，请使用如 '第234条' 或 '第二百三十四条之一' 的写法",
            {"input": source},
        )
    if not 1 <= number <= 999:
        raise ToolError(
            ErrorCode.INVALID_PARAM, f"条号 {number} 超出合理范围(1-999)", {"article_no": number}
        )

    # ---------- 2) 索引直取 ----------
    idx = store.get_index_by_number()
    hits = idx.get((number, variant), [])

    if not hits:
        raise ToolError(
            ErrorCode.NOT_FOUND,
            f"刑法中不存在 第{number}条{variant}",
            {
                "article_no": number,
                "article_no_cn": int_to_cn(number),
                "variant": variant,
                "available_variants": _available_variants(idx, number),
                "hint": "该条号可能已被删除，或变体后缀有误",
            },
        )

    snippet = p.get("snippet_chars", 0) or 0
    articles = [store.to_article_dict(c, snippet) for c in hits]
    main = articles[0]

    data: Dict[str, Any] = {
        "matched": True,
        "article_no": number,
        "article_no_cn": hits[0].get("条号", ""),
        "variant": variant,
        "normalized_ref": f"第{hits[0].get('条号', '')}条{variant}",
        "article": main,
        "duplicates": articles[1:],       # 正常应为空，非空说明语料有重复，需告警
        "context": None,
    }

    # ---------- 3) 可选上下文 ----------
    if p.get("with_context"):
        n = p.get("context_size", 1)
        nb = store.get_neighbors(main["article_id"], n)
        data["context"] = {
            "hierarchy_path": main["hierarchy_path"],
            "prev": [store.to_article_dict(c, snippet) for c in nb["prev"]],
            "next": [store.to_article_dict(c, snippet) for c in nb["next"]],
        }

    return data


def _available_variants(idx, number: int) -> List[str]:
    """条号存在但变体不匹配时，提示可用变体，便于 Agent 自我纠正。"""
    return sorted(v for (n, v) in idx.keys() if n == number)
