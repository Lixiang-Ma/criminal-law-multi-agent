# -*- coding: utf-8 -*-
"""
L4 · RRF（Reciprocal Rank Fusion）融合

选择 RRF 而非加权分数融合的理由：
  向量的 cosine 距离与 BM25 的分数【量纲完全不同】，直接加权需要归一化，
  而归一化系数随查询漂移、难以调参。RRF 只用「排名」不用「分数」，
  天然免疫量纲问题，是工业界混合检索的默认选择。

  score(d) = Σ_over_each_list  weight_list / (RRF_K + rank_d_in_list)
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

import config


def rrf_fuse(
    ranked_lists: Sequence[List[str]],
    weights: Sequence[float] = None,
    k: int = None,
    top_n: int = None,
) -> List[Tuple[str, float]]:
    """
    ranked_lists: 多路召回结果，每路是按相关性降序排列的 article_id 列表
    weights:      各路权重，默认等权
    k:            RRF 常数，默认 config.RRF_K（60）
    返回:          [(article_id, fused_score), ...] 降序
    """
    k = config.RRF_K if k is None else k
    if weights is None:
        weights = [1.0] * len(ranked_lists)

    scores: Dict[str, float] = {}
    for lst, w in zip(ranked_lists, weights):
        for rank, doc_id in enumerate(lst):
            scores[doc_id] = scores.get(doc_id, 0.0) + w / (k + rank + 1)

    fused = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    return fused[:top_n] if top_n else fused


def rrf_upper_bound(weights: Optional[Sequence[float]] = None, k: Optional[int] = None) -> float:
    """
    RRF 的理论最大值：某文档在所有通道都排第 1 时的得分 = Σw / (k+1)。

    这是把 RRF 分压回 [0,1] 的分母。没有它，RRF 的原始数值（k=60 时约 0.016~0.033）
    会被下游当成"相关性概率"与 0.30 之类的阈值比较，导致【任何结果都判为低置信】
    ——这正是检索置信度量纲事故的根因：RRF 是排名信号，不是概率。
    """
    k = config.RRF_K if k is None else k
    if not weights:
        weights = [1.0]
    total = float(sum(weights)) or 1.0
    return total / (k + 1)


def normalize_rrf(
    scores: Dict[str, float],
    weights: Optional[Sequence[float]] = None,
    k: Optional[int] = None,
) -> Dict[str, float]:
    """把 RRF 分按理论最大值归一到 [0,1]：两通道均排第 1 → 1.0，单通道排第 1 → w/Σw。"""
    if not scores:
        return {}
    upper = rrf_upper_bound(weights, k)
    if upper <= 0:
        return {key: 0.0 for key in scores}
    out: Dict[str, float] = {}
    for key, s in scores.items():
        try:
            v = float(s) / upper
        except (TypeError, ValueError):
            continue
        out[key] = round(min(1.0, max(0.0, v)), 6)
    return out
