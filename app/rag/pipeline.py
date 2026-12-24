# -*- coding: utf-8 -*-
"""
L4 · 检索公共管线：RRF 融合 + 交叉编码器精排（法条 / 判例共用）。

【为什么独立这个模块】
retriever.hybrid_search 与 case_retriever.hybrid_search_cases 原先各自维护一份
几乎逐行相同的「RRF 融合 → rerank 精排 → 降级」代码。两份副本意味着每次调参
（RRF_K / RERANK_CANDIDATES / RERANK_MIN_SCORE）都要改两处，且极易漏改一处
导致法条与判例检索行为悄悄漂移。本模块把这段共用逻辑收敛到一处，两侧只需各自
实现「单路召回」与「取文档文本」，融合 / 精排 / 降级统一在此处理。

返回的 scores 字典让调用方仍能按原样组装 item 的 match_source / scores 字段，
不影响对外契约与审计快照。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import config
from app.rag import fusion, reranker

# 公共返回类型别名，方便调用方标注
FuseResult = Tuple[
    List[str],            # final_ids：精排后的有序 id 列表
    Dict[str, float],     # vec_scores：{id: 向量相似度}
    Dict[str, float],     # bm_scores：{id: BM25 分数}
    Dict[str, float],     # rrf_scores：{id: RRF 融合分}（原始值，仅供审计）
    Dict[str, float],     # rerank_scores：{id: rerank 原始分}（未启用/失败时为空 dict，仅供审计）
    Dict[str, float],     # norm_scores：{id: 统一到 [0,1] 的相关性分}——下游阈值判定一律用这个
    str,                  # score_scale：norm_scores 的量纲来源，"rerank" 或 "rrf"
    List[str],            # degraded：降级标记列表
    Dict[str, int],       # timings：各阶段耗时（ms），含 rerank_ms
]

# norm_scores 的量纲来源标记
SCALE_RERANK = "rerank"
SCALE_RRF = "rrf"


def fuse_and_rerank(
    query: str,
    vec_hits: List[Tuple[str, float]],
    bm_hits: List[Tuple[str, float]],
    top_k: int,
    use_hybrid: bool,
    use_rerank: bool,
    get_doc_text: Callable[[str], Optional[str]],
) -> FuseResult:
    """
    RRF 融合 + rerank 精排的公共管线。

    参数：
      query           查询串（rerank 用）
      vec_hits        向量召回 [(id, similarity)]
      bm_hits         BM25 召回 [(id, score)]
      top_k           最终返回条数
      use_hybrid      是否启用混合（双通道 RRF 融合）
      use_rerank      是否启用交叉编码器精排
      get_doc_text    由 id 取文档文本的可调用对象，返回 None 表示该 id 无文本可重排

    返回 (final_ids, vec_scores, bm_scores, rrf_scores, rerank_scores,
          norm_scores, score_scale, degraded, timings)。

    【量纲约定】前四个 scores 字典都是【原始值】，只用于审计与问题排查；
    下游凡是跟阈值比较（RERANK_MIN_SCORE / RETRIEVAL_MIN_SCORE ...）的地方，
    一律使用 norm_scores（统一到 [0,1] 的相关性分）。
      · rerank 生效  → norm_scores 来自交叉编码器，经 sigmoid/logit 判定归一化
      · rerank 未生效 → norm_scores 来自 RRF，按理论最大值 Σw/(RRF_K+1) 归一化
    两者都落在 [0,1] 且语义一致，因此"关掉 rerank 就必然低置信"的量纲事故不再发生。

    降级链：
      · 双通道其一为空 → 单通道序 + 标记 hybrid_degraded_to_single_channel
      · rerank 不可用 / 失败 → 回退 RRF 序 + 标记 rerank_unavailable_fallback_rrf
      · rerank 后低于 RERANK_MIN_SCORE 的候选直接淘汰（见 reranker.apply_rerank_filter）
    """
    degraded: List[str] = []
    timings: Dict[str, int] = {}
    vec_scores = dict(vec_hits)
    bm_scores = dict(bm_hits)

    # ---------- 1) RRF 融合 ----------
    # RRF 只用排名、不用原始分数，免疫向量 cosine 与 BM25 分数量纲不同的问题。
    # rrf_weights 记录本次实际用到的通道权重——它是 RRF 归一化分母的来源，必须与之同步。
    if use_hybrid and vec_hits and bm_hits:
        rrf_weights: List[float] = [config.RRF_VEC_WEIGHT, config.RRF_BM25_WEIGHT]
        fused = fusion.rrf_fuse(
            [[i for i, _ in vec_hits], [i for i, _ in bm_hits]],
            weights=rrf_weights,
        )
    else:
        single = vec_hits or bm_hits
        if use_hybrid:
            degraded.append("hybrid_degraded_to_single_channel")
        rrf_weights = [1.0]
        fused = [(i, 1.0 / (config.RRF_K + r + 1)) for r, (i, _) in enumerate(single)]
    rrf_scores = dict(fused)

    # ---------- 2) 交叉编码器精排 ----------
    cand_ids = [i for i, _ in fused[: max(config.RERANK_CANDIDATES, top_k)]]
    rerank_scores: Dict[str, float] = {}
    final_ids: List[str]

    if use_rerank and cand_ids:
        t = time.perf_counter()
        docs = []
        for aid in cand_ids:
            text = get_doc_text(aid)
            if text:
                docs.append((aid, text))
        ranked = reranker.rerank(query, docs, top_k)
        timings["rerank_ms"] = int((time.perf_counter() - t) * 1000)
        if ranked is None:
            degraded.append("rerank_unavailable_fallback_rrf")
            final_ids = cand_ids[:top_k]
        else:
            # 截断阈值：rerank 后低于 RERANK_MIN_SCORE 的候选直接淘汰
            # （阈值比较在归一化空间进行，详见 reranker.apply_rerank_filter 注释）
            ranked = reranker.apply_rerank_filter(ranked, config.RERANK_MIN_SCORE)
            rerank_scores = dict(ranked)          # 原始分落审计
            final_ids = [i for i, _ in ranked]
    else:
        final_ids = cand_ids[:top_k]

    # ---------- 3) 量纲归一化：统一到 [0,1] 相关性分 ----------
    if rerank_scores:
        norm_scores = reranker.to_unit_interval(rerank_scores)
        score_scale = SCALE_RERANK
    else:
        norm_scores = fusion.normalize_rrf(rrf_scores, rrf_weights)
        score_scale = SCALE_RRF

    return (final_ids, vec_scores, bm_scores, rrf_scores, rerank_scores,
            norm_scores, score_scale, degraded, timings)
