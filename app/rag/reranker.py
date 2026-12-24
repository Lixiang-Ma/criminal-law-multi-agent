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
import math
import threading
from typing import Dict, List, Optional, Sequence, Tuple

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


def sigmoid(x: float) -> float:
    """logit → 概率，映射到 (0,1)。x 极大/极小时做数值裁剪，避免 OverflowError。"""
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x)) if x < 60 else 1.0
    ex = math.exp(x) if x > -60 else 0.0
    return ex / (1.0 + ex)


def to_unit_interval(scores: Dict[str, float]) -> Dict[str, float]:
    """
    【量纲归一化】把交叉编码器的原始输出统一压到 [0,1]，供置信度闸门与阈值比较使用。

    为什么必须做这一步：
      交叉编码器的 predict() 返回的是【logit】还是【已 sigmoid 的概率】，取决于
      模型 config 的 num_labels 与 sentence-transformers 的默认激活函数——这是
      模型侧的实现细节，随版本/权重包漂移。下游却拿它跟 RERANK_MIN_SCORE=0.05、
      RETRIEVAL_MIN_SCORE=0.30 这类【按 [0,1] 语义设定】的阈值做比较。
      一旦输出是 logit（典型区间约 [-10, 10]），阈值语义就整体失真：
      "不相关"的结果也会得到 0.9+ 的伪高分，或者反过来全部被判为低置信。

    归一化策略（RERANK_SCORE_SPACE 控制）：
      auto      —— 出现任何越界值（<0 或 >1）即判定为 logit，整体走 sigmoid；
                   否则视为已归一化的概率，原样通过（保持排序与数值不变）。
      logit     —— 无条件 sigmoid（模型明确输出 logit 时显式指定）。
      probability —— 无条件裁剪到 [0,1]（模型明确输出概率时显式指定）。
    """
    if not scores:
        return {}
    mode = (getattr(config, "RERANK_SCORE_SPACE", "auto") or "auto").lower()
    vals = list(scores.values())

    if mode == "logit" or (mode == "auto" and (min(vals) < 0.0 or max(vals) > 1.0)):
        return {k: round(sigmoid(float(v)), 6) for k, v in scores.items()}
    return {k: round(min(1.0, max(0.0, float(v))), 6) for k, v in scores.items()}


def apply_rerank_filter(
    ranked: List[Tuple[str, float]], min_score: float
) -> List[Tuple[str, float]]:
    """
    按得分阈值过滤重排结果（截断阈值）。

    min_score <= 0 视为不过滤（直接返回原序）。
    过滤后若【全部被淘汰】则回退到原 ranked——宁可保留噪声也不让召回归零，
    召回数为 0 比召回少量低分条文更危险（后者至少还能兜底，前者直接走 fallback）。

    【阈值比较在归一化空间进行】RERANK_MIN_SCORE 是按 [0,1] 相关性语义设定的，
    而 ranked 里的分数可能是 logit。若直接拿 logit 与 0.05 比较，语义随模型输出
    空间漂移（logit≥0.05 ≈ 概率≥0.51，比预期严格得多）。故先做量纲归一化再比较，
    但【返回原始分】——原始分要落审计（scores.rerank），不能被归一化覆盖。
    """
    if not ranked or min_score <= 0:
        return ranked
    norm = to_unit_interval(dict(ranked))
    kept = [(aid, s) for aid, s in ranked if norm.get(aid, 0.0) >= min_score]
    return kept if kept else ranked
