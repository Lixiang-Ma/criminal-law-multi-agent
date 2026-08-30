# -*- coding: utf-8 -*-
"""
L3 · 三个核心工具的 MCP 标准定义（JSON Schema）+ 轻量校验器

Schema 同时承担三个作用：
  1. 【契约】前后端/Agent 与工具之间的唯一接口约定；
  2. 【自描述】LLM 读 description + schema 即可自主决定何时调用、怎么传参，
     无需在 Prompt 里硬编码工具用法；
  3. 【护栏】调用前做参数校验，把非法输入挡在业务逻辑之外。

自实现校验器而不引入 jsonschema：只需支持 type/required/enum/范围/长度 这几类约束，
50 行足够，可减少企业环境的依赖审批成本。
"""
from __future__ import annotations

from typing import Any, Dict

import config
from app.mcp_server.envelope import ErrorCode, ToolError

# ==========================================================================
# 工具 1：法条混合检索
# ==========================================================================
SEARCH_ARTICLES = {
    "name": "law.search_articles",
    "title": "刑法法条混合检索",
    "description": (
        "根据自然语言问题或案情描述，在《中华人民共和国刑法》全部 507 条法条中执行"
        "「向量语义检索 + BM25 关键词检索 → RRF 融合 → 交叉编码器重排」的混合检索管线，"
        "返回最相关的 TOP_K 条法条原文及其完整的编/章/节层级元数据。"
        "适用场景：用户提出法律问题、描述案情事实、咨询某类行为如何定性。"
        "不适用：已明确知道条号时请改用 law.get_article_by_number（更快更准）。"
    ),
    "permission": "READ",
    "idempotent": True,
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "用户问题或案情描述，建议为完整语义的自然语言句子",
                "minLength": 1,
                "maxLength": config.MCP_MAX_QUERY_CHARS,
            },
            "top_k": {
                "type": "integer",
                "description": f"返回法条数量，默认 {config.TOP_K}",
                "minimum": 1,
                "maximum": config.MCP_MAX_TOP_K,
                "default": config.TOP_K,
            },
            "filters": {
                "type": "object",
                "description": "可选的层级范围限定，缩小检索域",
                "properties": {
                    "编": {"type": "string", "enum": ["总则", "分则"]},
                    "章": {"type": "string"},
                    "节": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "use_hybrid": {
                "type": "boolean",
                "description": f"是否启用向量+BM25混合检索，默认 {config.USE_HYBRID}",
                "default": config.USE_HYBRID,
            },
            "use_rerank": {
                "type": "boolean",
                "description": f"是否启用交叉编码器重排，默认 {config.USE_RERANK}。"
                               "关闭可提速约 1~2s，但精度下降",
                "default": config.USE_RERANK,
            },
            "include_scores": {
                "type": "boolean",
                "description": "是否返回各通道明细分数（调参/评测用），默认 false",
                "default": False,
            },
            "snippet_chars": {
                "type": "integer",
                "description": "法条正文截断长度，0 表示返回全文",
                "minimum": 0,
                "maximum": 2000,
                "default": config.MCP_SNIPPET_MAX_CHARS,
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}

# ==========================================================================
# 工具 2：法条精准定位
# ==========================================================================
GET_ARTICLE = {
    "name": "law.get_article_by_number",
    "title": "法条精准定位",
    "description": (
        "按条号精确获取刑法法条原文及其所属编/章/节上下文。"
        "内置中文数字归一化，「第234条」「第二百三十四条」「234」「刑法第234条之一」"
        "等写法均可识别。可选返回相邻条文作为上下文。"
        "适用场景：引用核验、用户直接询问某条内容、文书生成时补全法条原文。"
    ),
    "permission": "READ",
    "idempotent": True,
    "inputSchema": {
        "type": "object",
        "properties": {
            "article_ref": {
                "type": "string",
                "description": "法条引用，如 '第234条' / '第二百三十四条之一' / '234'",
                "minLength": 1,
                "maxLength": 50,
            },
            "article_no": {
                "type": "integer",
                "description": "条号（阿拉伯数字），与 article_ref 二选一",
                "minimum": 1,
                "maximum": 999,
            },
            "variant": {
                "type": "string",
                "description": "条文变体，如 '之一'；无变体传空字符串",
                "default": "",
            },
            "with_context": {
                "type": "boolean",
                "description": "是否返回同章节的前后相邻条文",
                "default": False,
            },
            "context_size": {
                "type": "integer",
                "description": "上下文各取几条",
                "minimum": 0, "maximum": 3, "default": 1,
            },
        },
        "anyOf": [{"required": ["article_ref"]}, {"required": ["article_no"]}],
        "additionalProperties": False,
    },
}

# ==========================================================================
# 工具 3：条件过滤检索
# ==========================================================================
FILTER_SEARCH = {
    "name": "law.filter_search",
    "title": "条件过滤定向检索",
    "description": (
        "在指定的编/章/节范围内做定向检索，满足专业法务的限定域查询需求。"
        "传 query 时在该范围内做语义排序；不传 query 时按条号顺序返回该范围全部法条（支持分页）。"
        "可叠加 keyword 做字面精确包含过滤。"
        "适用场景：「分则第五章侵犯财产罪里有哪些条文」「贪污贿赂罪中涉及数额的条款」。"
    ),
    "permission": "READ",
    "idempotent": True,
    "inputSchema": {
        "type": "object",
        "properties": {
            "book": {
                "type": "string",
                "description": "编，可选值：总则 / 分则",
                "enum": ["总则", "分则"],
            },
            "chapter": {"type": "string", "description": "章名，支持模糊包含匹配"},
            "section": {"type": "string", "description": "节名，支持模糊包含匹配"},
            "query": {
                "type": "string",
                "description": "可选的语义查询；提供则在限定范围内按相关度排序",
                "maxLength": config.MCP_MAX_QUERY_CHARS,
            },
            "keyword": {
                "type": "string",
                "description": "可选的字面关键词，要求法条正文必须包含",
                "maxLength": 50,
            },
            "top_k": {
                "type": "integer",
                "minimum": 1, "maximum": 100,
                "default": config.TOP_K,
                "description": "返回条数上限（浏览模式下可放宽到 100）",
            },
            "offset": {
                "type": "integer", "minimum": 0, "default": 0,
                "description": "分页偏移，仅浏览模式（无 query）生效",
            },
            "snippet_chars": {
                "type": "integer", "minimum": 0, "maximum": 2000,
                "default": config.MCP_SNIPPET_MAX_CHARS,
            },
        },
        "anyOf": [
            {"required": ["book"]}, {"required": ["chapter"]}, {"required": ["section"]},
        ],
        "additionalProperties": False,
    },
}

# ==========================================================================
# 工具 4：类案检索（知识扩面）
# ==========================================================================
CASE_SEARCH = {
    "name": "case.search_precedents",
    "title": "类案检索",
    "description": (
        "根据案情事实或自然语言描述，在刑事判决先例库中检索最相似的 Top-K 历史判例，"
        "返回每例的罪名认定、关联法条（仅现行《刑法》≤452 条）、刑期长短、罚金数额与判决摘要。"
        "适用场景：用户描述具体案情想看'同类案子实际怎么判'、类案同判参考、量刑区间佐证。"
        "不适用：单纯询问法条内容请改用 law.search_articles。"
    ),
    "permission": "READ",
    "idempotent": True,
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "案情事实或自然语言描述，建议为完整语义的句子",
                "minLength": 1,
                "maxLength": config.MCP_MAX_QUERY_CHARS,
            },
            "top_k": {
                "type": "integer",
                "description": f"返回相似判例数量，默认 {config.CASE_TOP_K}（判例卡片偏长，少而精）",
                "minimum": 1,
                "maximum": config.CASE_MAX_TOP_K,
                "default": config.CASE_TOP_K,
            },
            "crime_type": {
                "type": "string",
                "description": "可选的罪名字段过滤（子串匹配），缩小判例域",
                "maxLength": 50,
            },
            "use_rerank": {
                "type": "boolean",
                "description": f"是否启用交叉编码器重排，默认 {config.USE_RERANK}",
                "default": config.USE_RERANK,
            },
            "include_scores": {
                "type": "boolean",
                "description": "是否返回各通道明细分数（调参/评测用），默认 false",
                "default": False,
            },
            "snippet_chars": {
                "type": "integer",
                "description": "判决摘要截断长度（防长文本），0 表示返回入库摘要全量",
                "minimum": 0,
                "maximum": 2000,
                "default": config.CASE_JUDGMENT_SNIPPET,
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}

ALL_SCHEMAS = [SEARCH_ARTICLES, GET_ARTICLE, FILTER_SEARCH, CASE_SEARCH]


# ==========================================================================
# 轻量校验器
# ==========================================================================
_TYPE_MAP = {
    "string": str, "integer": int, "number": (int, float),
    "boolean": bool, "object": dict, "array": list,
}


def validate_params(params: Dict[str, Any], schema: Dict[str, Any], tool: str) -> Dict[str, Any]:
    """
    校验并【填充默认值】，返回规范化后的参数副本。
    校验失败抛 ToolError(INVALID_PARAM)，由装饰器转成标准错误信封。
    """
    props = schema.get("properties", {})
    out: Dict[str, Any] = {}

    def bad(msg, **d):
        raise ToolError(ErrorCode.INVALID_PARAM, msg, {"tool": tool, **d})

    # 未知参数拦截
    if not schema.get("additionalProperties", True):
        unknown = set(params) - set(props)
        if unknown:
            bad(f"存在未定义的参数: {sorted(unknown)}", allowed=sorted(props))

    # required
    for key in schema.get("required", []):
        if params.get(key) in (None, ""):
            bad(f"缺少必填参数 '{key}'", missing=key)

    # anyOf（至少满足一组 required）
    any_of = schema.get("anyOf")
    if any_of:
        groups = [g.get("required", []) for g in any_of]
        if not any(all(params.get(k) not in (None, "") for k in g) for g in groups):
            bad(f"参数不足，需至少提供其中一组: {groups}", any_of=groups)

    # 逐字段校验
    for key, spec in props.items():
        if key not in params or params[key] is None:
            if "default" in spec:
                out[key] = spec["default"]
            continue
        val = params[key]
        exp = _TYPE_MAP.get(spec.get("type"))
        # bool 是 int 的子类，需单独排除，避免 True 被当作合法 integer
        if exp and (not isinstance(val, exp) or (spec["type"] == "integer" and isinstance(val, bool))):
            bad(f"参数 '{key}' 类型应为 {spec['type']}，实际 {type(val).__name__}", field=key)
        if "enum" in spec and val not in spec["enum"]:
            bad(f"参数 '{key}' 取值非法，应为 {spec['enum']}", field=key, got=val)
        if isinstance(val, str):
            if len(val) < spec.get("minLength", 0):
                bad(f"参数 '{key}' 长度不足 {spec['minLength']}", field=key)
            if "maxLength" in spec and len(val) > spec["maxLength"]:
                bad(f"参数 '{key}' 超长（上限 {spec['maxLength']}）", field=key, length=len(val))
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if "minimum" in spec and val < spec["minimum"]:
                bad(f"参数 '{key}' 不得小于 {spec['minimum']}", field=key, got=val)
            if "maximum" in spec and val > spec["maximum"]:
                bad(f"参数 '{key}' 不得大于 {spec['maximum']}", field=key, got=val)
        out[key] = val

    return out
