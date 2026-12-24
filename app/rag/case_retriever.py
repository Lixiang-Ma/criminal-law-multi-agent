# -*- coding: utf-8 -*-
"""
L4 · 判例混合检索（知识扩面核心）

与刑法法条检索 `retriever.hybrid_search` 同构，但面向「判例库」：
  向量召回(Chroma criminal_cases) + BM25 召回(Fact 语料) → RRF 融合 → 交叉编码器重排 → TOP_K

【关键设计：案例文字过多问题的系统性处理】
  1. 入库侧：只把 Fact（≤1000 字）做嵌入与 BM25 语料；判决书全文（Full Document 可达数万字）
     绝不进向量/索引，从源头杜绝"长文本撑爆嵌入与上下文"。
  2. 返回侧：判决书展示一律截断到 config.CASE_JUDGMENT_SNIPPET（默认 280 字），
     判例卡片只携带 case_id / 罪名 / 关联法条 / 刑期 / 罚金 / 摘要——轻量且可溯源，
     不会在 LLM 上下文或前端卡片里灌入长篇判决。
  3. 数量侧：默认 CASE_TOP_K=3，"少而精"，避免一次返回几十份长判例淹没主答案。

复用约定：与 criminal_law 检索完全一致地复用 embedder / fusion / reranker / bm25，
不重复造轮子；判例集合与法条集合共存于同一 Chroma 目录，互不污染。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import config
from app.rag import bm25, embedder, pipeline, reranker

logger = logging.getLogger("mcp.case_retriever")

# ---------------- 单例：判例元数据 + BM25 索引 ----------------
_case_records: Optional[List[Dict[str, Any]]] = None
_case_bm25 = None
_lock = threading.Lock()


def _ensure_records_unlocked() -> List[Dict[str, Any]]:
    """读取判例元数据文件并写入模块单例。调用方必须已持有 _lock（不要在此函数内再次取锁）。"""
    global _case_records
    if _case_records is None:
        path = config.resolve_path(config.CASE_INDEX_PATH)
        recs: List[Dict[str, Any]] = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            recs.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
        _case_records = recs
    return _case_records


def get_case_records() -> List[Dict[str, Any]]:
    """加载判例元数据（BM25 语料 + 展示卡片），建库后必存在。"""
    if _case_records is None:
        with _lock:
            return _ensure_records_unlocked()
    return _case_records


def get_case_collection():
    """只读获取判例 Chroma 集合；未建库时返回 None（上层据此优雅降级）。"""
    try:
        import chromadb

        client = chromadb.PersistentClient(path=config.resolve_path(config.CHROMA_DIR))
        return client.get_collection(config.CASE_COLLECTION)
    except Exception as e:  # 未建库 / 集合不存在
        logger.warning("判例 Chroma 集合不可用（可能尚未 build_case_index）: %s", e)
        return None


def _get_bm25():
    """获取判例 BM25 索引单例。

    【不可在持有 _lock 时调用 get_case_records()】threading.Lock 不可重入：记录尚未
    加载时 get_case_records() 会再次申请同一把锁，线程自己锁死自己，调用永久挂起。
    正常检索链路先经 get_case_records() 加载记录、此时直接返回，不会触发；但任何
    在新进程里直接先调 _bm25_recall / _get_bm25 的路径都会卡死。因此这里在同一段
    临界区内直接完成"读文件 + 建索引"。
    """
    global _case_bm25
    if _case_bm25 is None:
        with _lock:
            if _case_bm25 is None:
                recs = _ensure_records_unlocked()
                corpus = [bm25.tokenize(r.get("fact", "")) for r in recs]
                _case_bm25 = bm25.BM25Index(corpus, config.BM25_K1, config.BM25_B)
    return _case_bm25


def _rec_by_id(case_id: str) -> Optional[Dict[str, Any]]:
    """case_{i} → 第 i 条判例记录。"""
    try:
        i = int(case_id.split("_")[1])
    except (IndexError, ValueError):
        return None
    recs = get_case_records()
    return recs[i] if 0 <= i < len(recs) else None


# 判决书尾部程序性套话（上诉权告知等），对类案比对无信息量，展示时剥离
_APPEAL_MARKERS = ("如不服本判决", "如不服本判决，", "如不服本判决:")


def _clean_judgment(text: str) -> str:
    """剥离判决书尾部程序性套话（上诉权告知等），仅保留裁判主文。"""
    for m in _APPEAL_MARKERS:
        idx = text.find(m)
        if idx != -1:
            return text[:idx].rstrip(" 。；;，")
    return text


def _to_case_card(rec: Dict[str, Any], snippet_chars: int) -> Dict[str, Any]:
    """判例记录 → 对外精简卡片。

    设计要点（防"案例文字过多" + 突出类案可比性）：
    - ``fact``（案情摘要）作为卡片主体：它才是混合检索的匹配依据，也是类案比对的核心。
    - ``judgment_snippet`` 仅保留裁判主文（剥离"如不服本判决…"套话），作为辅助结论行。
    """
    judgment = _clean_judgment(rec.get("judgment_snippet") or rec.get("judgment") or "")
    truncated = False
    if snippet_chars and len(judgment) > snippet_chars:
        judgment = judgment[:snippet_chars] + "…"
        truncated = True
    return {
        "case_id": rec.get("case_id", ""),
        "crime_type": rec.get("crime_type", ""),
        "law_articles": rec.get("law_articles") or [],   # 仅保留 ≤452 的有效现行法条号
        "sentence": rec.get("sentence", ""),
        "fine": rec.get("fine", ""),
        "fact": rec.get("fact", "") or "",               # 案情摘要（卡片主体，可展开）
        "judgment_snippet": judgment,
        "judgment_truncated": truncated,
    }


# ---------------------------------------------------------------- 单路召回
def _vector_recall(query: str, n: int) -> List[Tuple[str, float]]:
    col = get_case_collection()
    if col is None:
        return []
    vec = embedder.encode_query(query)
    res = col.query(query_embeddings=[vec], n_results=n, include=["distances"])
    ids = res.get("ids", [[]])[0]
    dists = res.get("distances", [[]])[0]
    return [(i, 1.0 - float(d)) for i, d in zip(ids, dists)]


def _bm25_recall(query: str, n: int) -> List[Tuple[str, float]]:
    idx = _get_bm25()
    recs = get_case_records()
    return [(f"case_{i}", s) for i, s in idx.search(query, n)]


# ---------------------------------------------------------------- 主管线
def hybrid_search_cases(
    query: str,
    top_k: Optional[int] = None,
    use_hybrid: Optional[bool] = None,
    use_rerank: Optional[bool] = None,
    snippet_chars: Optional[int] = None,
) -> Dict[str, Any]:
    """判例混合检索主入口，返回结构与法条检索对齐：items / strategy / degraded / timings_ms。"""
    t0 = time.perf_counter()
    top_k = config.CASE_TOP_K if top_k is None else top_k
    use_hybrid = config.CASE_USE_HYBRID if use_hybrid is None else use_hybrid
    use_rerank = config.USE_RERANK if use_rerank is None else use_rerank
    snippet_chars = (
        config.CASE_JUDGMENT_SNIPPET if snippet_chars is None else snippet_chars
    )

    recs = get_case_records()
    if not recs:
        return {
            "items": [],
            "strategy": _strategy(use_hybrid, use_rerank, top_k),
            "degraded": ["case_index_empty"],
            "timings_ms": {"total_ms": 0},
        }

    degraded: List[str] = []
    timings: Dict[str, int] = {}

    recall_n = max(
        config.FUSION_CANDIDATES if use_hybrid else config.RERANK_CANDIDATES, top_k
    )

    # ---------- 1) 多路召回 ----------
    t = time.perf_counter()
    vec_hits: List[Tuple[str, float]] = []
    try:
        vec_hits = _vector_recall(query, recall_n)
    except Exception as e:
        logger.warning("判例向量召回失败: %s", e)
        degraded.append("vector_recall_failed")
    timings["vector_ms"] = int((time.perf_counter() - t) * 1000)

    bm_hits: List[Tuple[str, float]] = []
    if use_hybrid:
        t = time.perf_counter()
        try:
            bm_hits = _bm25_recall(query, recall_n)
        except Exception as e:
            logger.warning("判例 BM25 召回失败: %s", e)
            degraded.append("bm25_recall_failed")
        timings["bm25_ms"] = int((time.perf_counter() - t) * 1000)

    if not vec_hits and not bm_hits:
        return {
            "items": [],
            "strategy": _strategy(use_hybrid, use_rerank, top_k),
            "degraded": degraded + ["all_recall_failed"],
            "timings_ms": timings,
        }

    # ---------- 2) RRF 融合 + 3) 交叉编码器精排（公共管线，与法条检索共用） ----------
    # 判例侧重排用案情摘要 fact（判决书全文不进索引，见模块头注释）。
    (
        final_ids, vec_scores, bm_scores, rrf_scores, rerank_scores,
        norm_scores, score_scale, pipe_degraded, pipe_timings,
    ) = pipeline.fuse_and_rerank(
        query, vec_hits, bm_hits, top_k, use_hybrid, use_rerank,
        get_doc_text=lambda aid: (_rec_by_id(aid) or {}).get("fact", ""),
    )
    degraded.extend(pipe_degraded)
    timings.update(pipe_timings)

    # ---------- 4) 组装输出（已内置截断阀门） ----------
    items: List[Dict[str, Any]] = []
    for rank, aid in enumerate(final_ids, start=1):
        rec = _rec_by_id(aid)
        if not rec:
            continue
        item = _to_case_card(rec, snippet_chars)
        in_v, in_b = aid in vec_scores, aid in bm_scores
        item.update(
            {
                "rank": rank,
                # 与法条检索同契约：score 恒为 [0,1] 相关性分（见 pipeline 量纲约定）
                "score": round(norm_scores.get(aid, 0.0), 6),
                "score_scale": score_scale,
                "match_source": "hybrid" if in_v and in_b else ("vector" if in_v else "bm25"),
                "scores": {
                    "vector": round(vec_scores[aid], 6) if in_v else None,
                    "bm25": round(bm_scores[aid], 6) if in_b else None,
                    "rrf": round(rrf_scores.get(aid, 0.0), 6),
                    "rerank": round(rerank_scores[aid], 6) if aid in rerank_scores else None,
                    "relevance": round(norm_scores.get(aid, 0.0), 6),
                },
            }
        )
        items.append(item)

    timings["total_ms"] = int((time.perf_counter() - t0) * 1000)
    return {
        "items": items,
        "strategy": _strategy(use_hybrid, use_rerank, top_k, score_scale),
        "degraded": degraded,
        "timings_ms": timings,
    }


def _strategy(use_hybrid, use_rerank, top_k, score_scale="none") -> Dict[str, Any]:
    return {
        "score_scale": score_scale,     # 本次 score 的量纲来源：rerank / rrf / none
        "use_hybrid": use_hybrid,
        "use_rerank": use_rerank and reranker.is_available(),
        "top_k": top_k,
        "recall_candidates": max(config.FUSION_CANDIDATES if use_hybrid else config.RERANK_CANDIDATES, top_k),
        "rerank_candidates": config.RERANK_CANDIDATES,
        "rrf_k": config.RRF_K,
        "rerank_min_score": config.RERANK_MIN_SCORE,
        "embed_model": config.EMBED_MODEL,
        "rerank_model": config.RERANKER_MODEL if use_rerank else None,
        "collection": config.CASE_COLLECTION,
    }
