# -*- coding: utf-8 -*-
"""
L5 · 数据访问层：Chroma 向量库 + 法条分片语料的统一入口

直接复用既有资产，【不重建、不修改】任何已有数据：
  - Chroma 持久化目录 config.CHROMA_DIR / 集合 config.COLLECTION（507 条，cosine）
  - 分片语料 config.CHUNKS_PATH（字段：编/章/节/条号/变体/层级路径/text）

分片仅 507 条（约 1MB），全量常驻内存，用于：
  - BM25 稀疏检索的语料源
  - 按条号/层级的精确定位与过滤（比走向量库更快且更准）
  - 引用核验时的原文比对
"""
from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional

import config

_client = None
_collection = None
_chunks: Optional[List[Dict[str, Any]]] = None
_by_article: Optional[Dict[str, List[Dict[str, Any]]]] = None
_lock = threading.Lock()

META_KEYS = ["编", "章", "节", "条号", "变体", "层级路径"]  # 与 build_chroma.py 一致


# ------------------------------------------------------------------ Chroma
def get_collection():
    """获取 Chroma 集合单例（只读使用）。"""
    global _client, _collection
    if _collection is None:
        with _lock:
            if _collection is None:
                import chromadb

                _client = chromadb.PersistentClient(
                    path=config.resolve_path(config.CHROMA_DIR)
                )
                _collection = _client.get_collection(config.COLLECTION)
    return _collection


def collection_count() -> int:
    return get_collection().count()


# ------------------------------------------------------------------ 语料
def get_chunks() -> List[Dict[str, Any]]:
    """加载全量分片，并补齐 article_id（与建库 ids 规则 art_{i} 严格对应）。"""
    global _chunks
    if _chunks is None:
        with _lock:
            if _chunks is None:
                from app.mcp_server.numeral import cn_to_int

                items: List[Dict[str, Any]] = []
                path = config.resolve_path(config.CHUNKS_PATH)
                with open(path, encoding="utf-8") as f:
                    for i, line in enumerate(f):
                        line = line.strip()
                        if not line:
                            continue
                        d = json.loads(line)
                        # article_id 必须与 build_chroma.py 的 ids 生成规则一致
                        d["article_id"] = f"art_{len(items)}"
                        # 预解析条号整数，避免各处重复解析；也是对外契约的统一来源
                        d["_no_int"] = cn_to_int(d.get("条号", ""))
                        items.append(d)
                _chunks = items
    return _chunks


def get_index_by_article() -> Dict[str, List[Dict[str, Any]]]:
    """
    建立 "条号|变体" → chunk 的倒排索引，供精确定位工具 O(1) 命中。
    key 形如 "二百三十四|" 或 "一百二十|之一"。
    """
    global _by_article
    if _by_article is None:
        with _lock:
            if _by_article is None:
                idx: Dict[str, List[Dict[str, Any]]] = {}
                for c in get_chunks():
                    key = f"{c.get('条号', '')}|{c.get('变体', '')}"
                    idx.setdefault(key, []).append(c)
                _by_article = idx
    return _by_article


def get_chunk_by_id(article_id: str) -> Optional[Dict[str, Any]]:
    chunks = get_chunks()
    try:
        i = int(article_id.split("_")[1])
    except (IndexError, ValueError):
        return None
    return chunks[i] if 0 <= i < len(chunks) else None


def list_hierarchy_values(level: str) -> List[str]:
    """列出某层级（编/章/节）的全部去重取值，供参数校验与目录浏览。"""
    seen, out = set(), []
    for c in get_chunks():
        v = c.get(level, "")
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


_by_number: Optional[Dict[tuple, List[Dict[str, Any]]]] = None


def get_index_by_number() -> Dict[tuple, List[Dict[str, Any]]]:
    """
    建立 (条号整数, 变体) → chunk 的索引。

    键由【真实语料的中文条号反推】而来，而非用规则生成中文数字去匹配，
    从根本上规避 "一百一十七" / "一百十七" 之类的写法差异导致的漏匹配。
    """
    global _by_number
    if _by_number is None:
        with _lock:
            if _by_number is None:
                idx: Dict[tuple, List[Dict[str, Any]]] = {}
                for c in get_chunks():
                    n = c.get("_no_int")
                    if n is None:
                        continue
                    idx.setdefault((n, c.get("变体", "")), []).append(c)
                _by_number = idx
    return _by_number


def get_neighbors(article_id: str, n: int = 1) -> Dict[str, List[Dict[str, Any]]]:
    """取某条法条的前后相邻条文，用于「精准定位」工具返回上下文。"""
    chunks = get_chunks()
    try:
        i = int(article_id.split("_")[1])
    except (IndexError, ValueError):
        return {"prev": [], "next": []}
    return {
        "prev": chunks[max(0, i - n):i],
        "next": chunks[i + 1:i + 1 + n],
    }


def to_article_dict(chunk: Dict[str, Any], snippet_chars: int = 0) -> Dict[str, Any]:
    """
    把内部 chunk 转为 MCP 对外输出的标准法条对象（字段名统一为英文键）。

    【统一契约】三个工具返回的法条对象结构完全一致：
      article_no    → 整数 234        （供程序比对、引用核验）
      article_no_cn → "二百三十四"     （语料原文写法）
      article_ref   → "第二百三十四条" （规范化引用串，供文书直接引用）
    早期版本 article_no 在检索工具里是中文串、在定位工具里是整数，
    这种不一致会让下游 Agent 写出两套解析逻辑，已统一修正。
    """
    text = chunk.get("text", "")
    truncated = False
    if snippet_chars and len(text) > snippet_chars:
        text = text[:snippet_chars] + "…"
        truncated = True
    no_cn = chunk.get("条号", "")
    variant = chunk.get("变体", "")
    return {
        "article_id": chunk.get("article_id", ""),
        "article_no": chunk.get("_no_int"),
        "article_no_cn": no_cn,
        "article_ref": f"第{no_cn}条{variant}",
        "variant": variant,
        "book": chunk.get("编", ""),
        "chapter": chunk.get("章", ""),
        "section": chunk.get("节", ""),
        "hierarchy_path": chunk.get("层级路径", ""),
        "text": text,
        "truncated": truncated,
    }
