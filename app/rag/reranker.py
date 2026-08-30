# -*- coding: utf-8 -*-
"""
L4 · 交叉编码器重排（bge-reranker-v2-m3）

与双塔向量检索的分工：
  - 向量/BM25 负责【召回】：从 507 条里快速捞出 15~20 条候选，追求 Recall；
  - Reranker  负责【精排】：query 与 doc 拼接后过一次交叉注意力，精度显著更高，
    但算力开销大，只能用于少量候选，追求 Precision。

模型体积较大（约 2.2GB），采用懒加载；加载失败或超时时返回 None，
由 retriever 自动降级为 RRF 融合序，保证工具【永不因重排失败而不可用】。
"""
from __future__ import annotations

import logging
import threading
from typing import List, Optional, Sequence, Tuple

import config

logger = logging.getLogger("mcp.rerank")

_reranker = None
_load_failed = False
_lock = threading.Lock()


def get_reranker():
    """懒加载 CrossEncoder；失败后置位 _load_failed，避免每次调用重复尝试。"""
    global _reranker, _load_failed
    if _load_failed:
        return None
    if _reranker is None:
        with _lock:
            if _reranker is None and not _load_failed:
                try:
                    from sentence_transformers import CrossEncoder

                    _reranker = CrossEncoder(
                        config.resolve_path(config.RERANKER_MODEL), max_length=512
                    )
                except Exception as e:  # 模型缺失/显存不足/依赖版本问题
                    logger.warning("reranker 加载失败，后续将降级为 RRF 序: %s", e)
                    _load_failed = True
                    return None
    return _reranker


def rerank(
    query: str, docs: Sequence[Tuple[str, str]], top_k: int
) -> Optional[List[Tuple[str, float]]]:
    """
    query: 用户查询
    docs:  [(article_id, text), ...] 候选集
    返回:   [(article_id, rerank_score), ...] 降序；不可用时返回 None（触发降级）
    """
    if not docs:
        return []

    model = get_reranker()
    if model is None:
        return None

    try:
        pairs = [[query, text] for _, text in docs]
        scores = model.predict(pairs)
        ranked = sorted(
            ((doc_id, float(s)) for (doc_id, _), s in zip(docs, scores)),
            key=lambda x: x[1],
            reverse=True,
        )
        return ranked[:top_k]
    except Exception as e:
        logger.warning("rerank 推理失败，降级为 RRF 序: %s", e)
        return None


def is_available() -> bool:
    return not _load_failed


def warmup() -> bool:
    """预加载重排模型，避免首个请求冷启动（~13s 权重加载）拖垮工具超时。

    在 server 启动时调用；加载失败不影响可用性（调用时自动降级为 RRF 序）。
    """
    if not config.USE_RERANK:
        return False
    try:
        return get_reranker() is not None
    except Exception as e:  # noqa: BLE001
        logger.warning("reranker 预热失败，将按需懒加载/降级: %s", e)
        return False


def apply_rerank_filter(
    ranked: List[Tuple[str, float]], min_score: float
) -> List[Tuple[str, float]]:
    """
    按得分阈值过滤重排结果（截断阈值）。

    min_score <= 0 视为不过滤（直接返回原序）。
    过滤后若【全部被淘汰】则回退到原 ranked——宁可保留噪声也不让召回归零，
    召回数为 0 比召回少量低分条文更危险（后者至少还能兜底，前者直接走 fallback）。
    """
    if not ranked or min_score <= 0:
        return ranked
    kept = [(aid, s) for aid, s in ranked if s >= min_score]
    return kept if kept else ranked
