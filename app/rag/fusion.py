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

from typing import Dict, List, Sequence, Tuple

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
