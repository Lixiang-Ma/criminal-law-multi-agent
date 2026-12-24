# -*- coding: utf-8 -*-
"""
L4 · 服务预热

【为什么这个模块是必需的 —— 实测教训】
  冒烟测试中，law.search_articles 的【首次】调用直接 TIMEOUT(25s)：
  因为该请求内要同时冷加载 bge-base(约0.4GB) + bge-reranker-v2-m3(约2.2GB)，
  而模型加载耗时被算进了工具的超时预算里。第二次及以后调用均正常（秒级）。

  结论：模型加载【绝不能发生在请求链路内】。服务启动时必须预热，
  否则第一个真实用户必然踩到超时——这是典型的冷启动事故。

调用时机：
  - MCP Server 启动时（server.py 已接入）
  - LangGraph 应用初始化时
  - 压测/评测脚本开始前
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict

import config

logger = logging.getLogger("mcp.warmup")

_warmed = False


def preload(with_rerank: bool = None, verbose: bool = False) -> Dict[str, Any]:
    """
    预加载全部重型资源。返回各阶段耗时，便于观测启动性能。
    幂等：重复调用直接返回缓存结果。
    """
    global _warmed
    with_rerank = config.USE_RERANK if with_rerank is None else with_rerank
    report: Dict[str, Any] = {}

    def _step(name: str, fn):
        t = time.perf_counter()
        try:
            fn()
            report[name] = {"ok": True, "ms": int((time.perf_counter() - t) * 1000)}
        except Exception as e:
            report[name] = {
                "ok": False, "ms": int((time.perf_counter() - t) * 1000),
                "error": f"{type(e).__name__}: {e}",
            }
        if verbose:
            r = report[name]
            print(f"    [{'OK ' if r['ok'] else 'ERR'}] {name:<12} {r['ms']:>6}ms"
                  f"{'  ' + r.get('error', '') if not r['ok'] else ''}")

    from app.rag import bm25, embedder, reranker, store

    _step("chunks", lambda: store.get_chunks())
    _step("chroma", lambda: store.collection_count())
    _step("number_idx", lambda: store.get_index_by_number())
    _step("bm25_index", lambda: bm25.get_index())
    _step("embedder", lambda: embedder.encode_query("预热"))
    if with_rerank:
        _step("reranker", lambda: reranker.rerank("预热", [("art_0", "预热文本")], 1))

    # 判例侧（类案检索）：集合打开、2505 条元数据读取、BM25 建索引都要在启动时做完。
    # 未建库 / 集合打不开时这一段会失败——记为失败但不影响法条检索的可用性。
    if config.CASE_SEARCH_ENABLED:
        from app.rag import case_retriever

        _step("case_records", lambda: case_retriever.get_case_records())
        _step("case_chroma", lambda: case_retriever.get_case_collection())
        _step("case_bm25_index", lambda: case_retriever._get_bm25())

    report["total_ms"] = sum(v["ms"] for v in report.values() if isinstance(v, dict))
    _warmed = all(v["ok"] for v in report.values() if isinstance(v, dict))
    logger.info("预热完成 total=%dms ok=%s", report["total_ms"], _warmed)
    return report


def is_warmed() -> bool:
    return _warmed
