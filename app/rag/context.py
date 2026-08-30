# -*- coding: utf-8 -*-
"""
L4 · 法条上下文补全

【解决的问题】
召回结果往往是"孤立条文"。但刑法是体系化法典，一条文的定性常常依赖：
  - 它在整部法典中的【位置】（哪编/哪章/哪节）——决定它调整的是哪类社会关系；
  - 它的【相邻条文】（前一条/后一条）——往往规定同类行为或承接关系，
    是判断"此罪与彼罪""本罪与他罪"的关键背景。
单看一条文，大模型容易误读其边界。补上章节说明 + 相邻法条，
等于给模型一份"局部目录 + 上下文窗口"，显著提升理解精度。

【设计要点】
1. 复用既有能力：章节信息来自 chunk 的 编/章/节/层级路径，相邻法条来自 store.get_neighbors。
2. 只【附加】context 字段，绝不改主条文 text，保证下游引用核验（C1/C2）仍对原文逐字比对。
3. 受 USE_CONTEXT_COMPLETION 总开关控制；相邻法条条数 / 章节开关 / 截断长度均可调。
4. 相邻法条文本截断（CONTEXT_SNIPPET_CHARS），避免上下文过长稀释主条文。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import config
from app.rag import store


def _chapter_block(chunk: Dict[str, Any]) -> Dict[str, str]:
    """从 chunk 抽取所属编/章/节说明，作为体系位置上下文。"""
    return {
        "book": chunk.get("编", ""),
        "chapter": chunk.get("章", ""),
        "section": chunk.get("节", ""),
        "hierarchy_path": chunk.get("层级路径", ""),
    }


def enrich_with_context(
    items: List[Dict[str, Any]],
    neighbors: Optional[int] = None,
    include_chapter: Optional[bool] = None,
    snippet_chars: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    为召回法条列表每条附加 context 字段（章节说明 + 相邻法条）。

    context 结构：
      {
        "chapter": {book, chapter, section, hierarchy_path},   # 体系位置
        "prev": [article_dict, ...],                            # 前 N 条
        "next": [article_dict, ...]                             # 后 N 条
      }
    无变化则返回原列表（不引入新对象，避免破坏引用语义）。
    """
    if not config.USE_CONTEXT_COMPLETION or not items:
        return items

    n = config.CONTEXT_NEIGHBORS if neighbors is None else neighbors
    inc_ch = config.CONTEXT_INCLUDE_CHAPTER if include_chapter is None else include_chapter
    snip = config.CONTEXT_SNIPPET_CHARS if snippet_chars is None else snippet_chars

    for item in items:
        aid = item.get("article_id")
        if not aid:
            continue
        ck = store.get_chunk_by_id(aid)
        if ck is None:
            continue

        ctx: Dict[str, Any] = {}
        if inc_ch:
            ctx["chapter"] = _chapter_block(ck)

        if n and n > 0:
            nb = store.get_neighbors(aid, n)
            ctx["prev"] = [store.to_article_dict(c, snip) for c in nb.get("prev", [])]
            ctx["next"] = [store.to_article_dict(c, snip) for c in nb.get("next", [])]

        if ctx:
            item["context"] = ctx

    return items
