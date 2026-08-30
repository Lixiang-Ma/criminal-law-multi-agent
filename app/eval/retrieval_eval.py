# -*- coding: utf-8 -*-
"""
法条推荐召回评测（核心、离线可跑）。

复用生产环境的 hybrid_search（向量 + BM25 + RRF + 交叉编码器重排），
对每条判决的 Fact 检索 top_k 法条，提取预测 article_no 集合，
与 gold Law Articles 计算 recall@k / precision@k / MRR / nDCG@k。

因为复用同一条检索链路，测出的就是系统在生产中的真实检索质量，
而非另写一套"玩具检索"的自娱自乐指标。
"""
from __future__ import annotations

import logging
import time
from typing import Dict, List

from app.eval import dataset, metrics
from app.rag import retriever

logger = logging.getLogger("eval.retrieval")


def run(
    limit: int = 300,
    top_k: int = 10,
    ks: tuple = (1, 3, 5, 10),
    data_path: str = None,
    use_rerank: bool = True,
) -> Dict:
    t0 = time.perf_counter()
    cases = dataset.load_judge(path=data_path, limit=limit, require_articles=True)
    logger.info("加载评测用例 %d 条（require_articles）", len(cases))

    pairs: List[tuple] = []
    degraded_counts: Dict[str, int] = {}
    timings: List[float] = []
    empty = 0
    errors = 0
    for c in cases:
        ts = time.perf_counter()
        try:
            res = retriever.hybrid_search(c["fact"], top_k=top_k, use_rerank=use_rerank)
        except Exception as e:  # noqa: BLE001
            logger.warning("用例 %s 检索失败，跳过：%s", c.get("case_id"), e)
            errors += 1
            continue
        timings.append((time.perf_counter() - ts) * 1000)
        for d in res.get("degraded", []) or []:
            degraded_counts[d] = degraded_counts.get(d, 0) + 1
        pred = [it["article_no"] for it in res["items"] if it.get("article_no") is not None]
        if not pred:
            empty += 1
        pairs.append((pred, c["gold_articles"]))

    agg = metrics.aggregate_retrieval(pairs, ks)
    avg_ms = sum(timings) / len(timings) if timings else 0.0
    p95_ms = sorted(timings)[int(len(timings) * 0.95) - 1] if timings else 0.0

    return {
        "task": "retrieval_recall",
        "data_source": data_path or "data/raw/all.json",
        "n_cases": len(cases),
        "n_evaluated": len(pairs),
        "n_errors": errors,
        "top_k_requested": top_k,
        "use_rerank": use_rerank,
        "ks": list(ks),
        "metrics": agg,
        "avg_latency_ms": round(avg_ms, 2),
        "p95_latency_ms": round(p95_ms, 2),
        "empty_retrieval": empty,
        "degraded_counts": degraded_counts,
        "elapsed_sec": round(time.perf_counter() - t0, 1),
    }
