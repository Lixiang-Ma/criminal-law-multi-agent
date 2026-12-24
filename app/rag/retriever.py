# -*- coding: utf-8 -*-
"""
L4 · 混合检索管线（三个 MCP 工具共用的检索内核）

           ┌─ 向量召回 (Chroma, FUSION_CANDIDATES) ─┐
  query ──┤                                          ├─ RRF 融合 ─ 取 RERANK_CANDIDATES ─ 交叉编码器精排 ─ TOP_K
           └─ BM25 召回 (稀疏, FUSION_CANDIDATES) ──┘

全部参数取自 config.py，不硬编码：
  USE_HYBRID / FUSION_CANDIDATES / RRF_K / USE_RERANK / RERANK_CANDIDATES / TOP_K

【降级链】任一环节失败都不会导致工具不可用：
  L1 精排失败      → 用 RRF 融合序
  L2 BM25 失败     → 退化为纯向量检索
  L3 向量失败      → 退化为纯 BM25 检索
  L4 结果不足      → 放宽过滤条件做一次兜底补召回
每次降级都记录在返回的 degraded 列表中，对上层与审计【完全透明】。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import config
from app.rag import bm25, context, embedder, pipeline, reranker, store

logger = logging.getLogger("mcp.retriever")

HIER_KEYS = ("编", "章", "节")


# ---------------------------------------------------------------- 过滤器
def build_chroma_where(filters: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """
    把 {编/章/节: 值} 转成 Chroma 的 where 语法。
    值可以是字符串（等值 $eq）或字符串列表（多选 $in，用于章节名模糊匹配到多个结果）。
    """
    if not filters:
        return None
    conds = []
    for k, v in filters.items():
        if not v:
            continue
        if isinstance(v, (list, tuple, set)):
            vals = [x for x in v if x]
            if not vals:
                continue
            conds.append({k: {"$in": list(vals)}} if len(vals) > 1 else {k: {"$eq": vals[0]}})
        else:
            conds.append({k: {"$eq": v}})
    if not conds:
        return None
    return conds[0] if len(conds) == 1 else {"$and": conds}


def _match(actual: str, expect: Any) -> bool:
    if isinstance(expect, (list, tuple, set)):
        return actual in expect
    return actual == expect


def allowed_indices(filters: Optional[Dict[str, Any]]) -> Optional[Set[int]]:
    """为 BM25 计算允许参与打分的文档下标集合（与向量侧过滤保持等价）。"""
    if not filters or not any(filters.values()):
        return None
    idx = set()
    for i, c in enumerate(store.get_chunks()):
        if all(not v or _match(c.get(k, ""), v) for k, v in filters.items()):
            idx.add(i)
    return idx


# ---------------------------------------------------------------- 单路召回
def _vector_recall(
    query: str, n: int, where: Optional[Dict[str, Any]]
) -> List[Tuple[str, float]]:
    """向量召回，返回 [(article_id, similarity)]。cosine 空间下 sim = 1 - distance。"""
    vec = embedder.encode_query(query)
    col = store.get_collection()
    kw: Dict[str, Any] = {
        "query_embeddings": [vec],
        "n_results": n,
        "include": ["distances"],
    }
    if where:
        kw["where"] = where
    res = col.query(**kw)
    ids = res.get("ids", [[]])[0]
    dists = res.get("distances", [[]])[0]
    return [(i, 1.0 - float(d)) for i, d in zip(ids, dists)]


def _bm25_recall(
    query: str, n: int, allowed: Optional[Set[int]]
) -> List[Tuple[str, float]]:
    return bm25.search(query, n, allowed)


# ---------------------------------------------------------------- 主管线
def hybrid_search(
    query: str,
    top_k: Optional[int] = None,
    filters: Optional[Dict[str, str]] = None,
    use_hybrid: Optional[bool] = None,
    use_rerank: Optional[bool] = None,
    snippet_chars: Optional[int] = None,
    enrich_context: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    混合检索主入口。

    返回 {
      "items": [ {法条对象..., score, rank, match_source, scores:{...}} ],
      "strategy": {...},   # 本次实际生效的策略，保证结果可复现（企业审计刚需）
      "degraded": [...],   # 发生过的降级项
      "timings_ms": {...}, # 各阶段耗时，用于性能归因
    }
    """
    t0 = time.perf_counter()
    top_k = config.TOP_K if top_k is None else top_k
    use_hybrid = config.USE_HYBRID if use_hybrid is None else use_hybrid
    use_rerank = config.USE_RERANK if use_rerank is None else use_rerank
    snippet_chars = (
        config.MCP_SNIPPET_MAX_CHARS if snippet_chars is None else snippet_chars
    )
    enrich_context = (
        config.USE_CONTEXT_COMPLETION if enrich_context is None else enrich_context
    )

    degraded: List[str] = []
    timings: Dict[str, int] = {}
    where = build_chroma_where(filters)
    allowed = allowed_indices(filters)

    # 召回宽度：要 rerank 就多召回一些候选喂给精排
    recall_n = max(
        config.FUSION_CANDIDATES if use_hybrid else config.RERANK_CANDIDATES,
        top_k,
    )

    # ---------- 1) 多路召回 ----------
    t = time.perf_counter()
    vec_hits: List[Tuple[str, float]] = []
    try:
        vec_hits = _vector_recall(query, recall_n, where)
    except Exception as e:
        logger.warning("向量召回失败: %s", e)
        degraded.append("vector_recall_failed")
    timings["vector_ms"] = int((time.perf_counter() - t) * 1000)

    bm_hits: List[Tuple[str, float]] = []
    if use_hybrid:
        t = time.perf_counter()
        try:
            bm_hits = _bm25_recall(query, recall_n, allowed)
        except Exception as e:
            logger.warning("BM25 召回失败: %s", e)
            degraded.append("bm25_recall_failed")
        timings["bm25_ms"] = int((time.perf_counter() - t) * 1000)

    if not vec_hits and not bm_hits:
        return {
            "items": [],
            "strategy": _strategy(use_hybrid, use_rerank, top_k, recall_n, filters),
            "degraded": degraded + ["all_recall_failed"],
            "timings_ms": timings,
        }

    # ---------- 2) RRF 融合 + 3) 交叉编码器精排（公共管线，与判例检索共用） ----------
    # 法条侧重排用条文原文 text；get_doc_text 返回 None 的 id 会被管线跳过。
    (
        final_ids, vec_scores, bm_scores, rrf_scores, rerank_scores,
        norm_scores, score_scale, pipe_degraded, pipe_timings,
    ) = pipeline.fuse_and_rerank(
        query, vec_hits, bm_hits, top_k, use_hybrid, use_rerank,
        get_doc_text=lambda aid: (store.get_chunk_by_id(aid) or {}).get("text", ""),
    )
    degraded.extend(pipe_degraded)
    timings.update(pipe_timings)

    # ---------- 4) 结果兜底 ----------
    # 兜底项不进 rrf/rerank 分数字典（它们没参与融合），否则 score 恒为 0 会被
    # 下游误读成"相关性为 0"。故单独记录兜底向量相似度，并如实标注 match_source。
    fallback_scores: Dict[str, float] = {}
    if len(final_ids) < config.MCP_MIN_RESULTS and config.MCP_DEGRADE_ON_ERROR:
        try:
            fb = _vector_recall(query, config.MCP_FALLBACK_TOP_K, None)
            extra = [i for i, _ in fb if i not in final_ids]
            if extra:
                fallback_scores = {i: s for i, s in fb if i in extra}
                final_ids.extend(extra[: config.MCP_FALLBACK_TOP_K])
                degraded.append("fallback_global_vector_recall")
        except Exception as e:  # noqa: BLE001
            logger.warning("兜底补召回失败: %s", e, exc_info=True)

    # ---------- 5) 组装输出 ----------
    items: List[Dict[str, Any]] = []
    for rank, aid in enumerate(final_ids, start=1):
        ck = store.get_chunk_by_id(aid)
        if not ck:
            continue
        item = store.to_article_dict(ck, snippet_chars)
        in_v, in_b = aid in vec_scores, aid in bm_scores
        in_fb = aid in fallback_scores
        if in_fb:
            # 兜底项：只有向量相似度（cosine sim 可能因浮点略越界，裁剪后入 [0,1]）
            relevance = min(1.0, max(0.0, float(fallback_scores[aid])))
            match_source = "fallback"
        else:
            relevance = norm_scores.get(aid, 0.0)
            match_source = (
                "hybrid" if in_v and in_b else ("vector" if in_v else "bm25")
            )
        item.update(
            {
                "rank": rank,
                # 【对外契约】score 恒为 [0,1] 相关性分，与 RETRIEVAL_MIN_SCORE 同量纲。
                # 历史 bug：这里曾直接吐 rerank 原始 logit（未按概率归一化）或 RRF 原始分
                # （≈0.016），而下游按 [0,1] 设阈值 0.30 → 关掉 rerank 时全部误判为低置信。
                "score": round(relevance, 6),
                "score_scale": "fallback_vector" if in_fb else score_scale,
                "match_source": match_source,
                "scores": {
                    "vector": round(vec_scores[aid], 6) if in_v else None,
                    "bm25": round(bm_scores[aid], 6) if in_b else None,
                    "rrf": round(rrf_scores.get(aid, 0.0), 6),
                    "rerank": (
                        round(rerank_scores[aid], 6) if aid in rerank_scores else None
                    ),
                    "relevance": round(relevance, 6),
                    "fallback_vector": (
                        round(fallback_scores[aid], 6) if in_fb else None
                    ),
                },
            }
        )
        items.append(item)

    timings["total_ms"] = int((time.perf_counter() - t0) * 1000)

    # ---------- 6) 法条上下文补全 ----------
    # 每条召回法条附上所属编/章/节说明 + 相邻法条（prev/next），提升大模型理解精度。
    # 只附加 context 字段，不改主条文 text，下游引用核验（C1/C2）仍对原文逐字比对。
    if enrich_context:
        items = context.enrich_with_context(items)

    return {
        "items": items,
        "strategy": _strategy(use_hybrid, use_rerank, top_k, recall_n, filters,
                              enrich_context, score_scale),
        "degraded": degraded,
        "timings_ms": timings,
    }


def _strategy(use_hybrid, use_rerank, top_k, recall_n, filters,
              enrich_context=False, score_scale="none") -> Dict[str, Any]:
    """记录生效策略——同样的 query + 同样的 strategy 必须能复现同样的结果。"""
    return {
        "score_scale": score_scale,     # 本次 score 的量纲来源：rerank / rrf / none
        "use_hybrid": use_hybrid,
        "use_rerank": use_rerank and reranker.is_available(),
        "top_k": top_k,
        "recall_candidates": recall_n,
        "rerank_candidates": config.RERANK_CANDIDATES,
        "rrf_k": config.RRF_K,
        "rrf_weights": {"vector": config.RRF_VEC_WEIGHT, "bm25": config.RRF_BM25_WEIGHT},
        "rerank_min_score": config.RERANK_MIN_SCORE,
        "context_completion": enrich_context and config.USE_CONTEXT_COMPLETION,
        "embed_model": config.EMBED_MODEL,
        "rerank_model": config.RERANKER_MODEL if use_rerank else None,
        "filters": filters or {},
        "collection": config.COLLECTION,
    }
