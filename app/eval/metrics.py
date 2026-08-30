# -*- coding: utf-8 -*-
"""评测指标：检索排序指标 + 多标签分类指标。

全部为纯函数、可单测；不依赖任何外部状态。
"""
from __future__ import annotations

import math
from typing import Dict, List, Sequence, Set


# ==========================================================================
# 检索排序指标
# ==========================================================================
def recall_at_k(predicted: Sequence[int], gold: Set[int], k: int) -> float:
    """命中数 / gold 规模。predicted 为有序的 article_no 列表。"""
    if not gold:
        return 0.0
    pred_k = set(predicted[:k])
    return len(pred_k & gold) / len(gold)


def precision_at_k(predicted: Sequence[int], gold: Set[int], k: int) -> float:
    """命中数 / k（标准定义，分母为 k 而非实际返回数）。"""
    pred_k = set(predicted[:k])
    return len(pred_k & gold) / k


def mrr(predicted: Sequence[int], gold: Set[int]) -> float:
    """首个命中项的倒数排名；无命中为 0。"""
    gold = set(gold)
    for i, p in enumerate(predicted, start=1):
        if p in gold:
            return 1.0 / i
    return 0.0


def ndcg_at_k(predicted: Sequence[int], gold: Set[int], k: int) -> float:
    """二值相关性下的 nDCG@k。"""
    gold = set(gold)
    dcg = 0.0
    for i, p in enumerate(predicted[:k], start=1):
        if p in gold:
            dcg += 1.0 / math.log2(i + 1)
    ideal_n = min(len(gold), k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_n + 1))
    return dcg / idcg if idcg > 0 else 0.0


def aggregate_retrieval(
    pairs: List[tuple], ks: Sequence[int] = (1, 3, 5, 10)
) -> Dict[str, float]:
    """pairs: [(predicted_list, gold_set), ...] → 各 k 的均值指标。"""
    out: Dict[str, float] = {}
    n = len(pairs) or 1
    for k in ks:
        r = p = m = nd = 0.0
        for pred, gold in pairs:
            r += recall_at_k(pred, gold, k)
            p += precision_at_k(pred, gold, k)
            m += mrr(pred, gold)
            nd += ndcg_at_k(pred, gold, k)
        out[f"recall@{k}"] = r / n
        out[f"precision@{k}"] = p / n
        out[f"mrr@{k}"] = m / n
        out[f"ndcg@{k}"] = nd / n
    return out


# ==========================================================================
# 多标签分类指标（罪名预测等）
# ==========================================================================
def multilabel_metrics(
    preds: Sequence[Set[str]], golds: Sequence[Set[str]]
) -> Dict[str, float]:
    """micro-P/R/F1 + 精确匹配率（集合完全相等）。"""
    tp = fp = fn = 0
    exact = 0
    n = len(preds) or 1
    for p, g in zip(preds, golds):
        p, g = set(p), set(g)
        tp += len(p & g)
        fp += len(p - g)
        fn += len(g - p)
        if p == g:
            exact += 1
    micro_p = tp / (tp + fp) if (tp + fp) else 0.0
    micro_r = tp / (tp + fn) if (tp + fn) else 0.0
    micro_f1 = (
        2 * micro_p * micro_r / (micro_p + micro_r)
        if (micro_p + micro_r)
        else 0.0
    )
    return {
        "micro_precision": micro_p,
        "micro_recall": micro_r,
        "micro_f1": micro_f1,
        "exact_match": exact / n,
    }


def macro_f1(
    preds: Sequence[Set[str]], golds: Sequence[Set[str]]
) -> float:
    """逐标签 F1 的宏平均（类别不均衡时比 micro 更稳健）。"""
    labels: Set[str] = set()
    for p, g in zip(preds, golds):
        labels |= set(p) | set(g)
    if not labels:
        return 0.0
    f1_sum = 0.0
    for lab in labels:
        tp = fp = fn = 0
        for p, g in zip(preds, golds):
            in_p = lab in p
            in_g = lab in g
            if in_p and in_g:
                tp += 1
            elif in_p and not in_g:
                fp += 1
            elif (not in_p) and in_g:
                fn += 1
        prec = tp / (tp + fp) if (tp + fp) else 0.0
        rec = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        f1_sum += f1
    return f1_sum / len(labels)
