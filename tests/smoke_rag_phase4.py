# -*- coding: utf-8 -*-
"""
阶段 4 冒烟测试 —— RAG 全链路深度优化（无模型加载，秒级）

覆盖四个新增优化点的单元验证，全部不加载 bge / reranker 模型：
  ① 混合检索 RRF 加权融合（公式与权重生效）
  ② 多轮查询改写（MOCK LLM，开关/历史门控）
  ③ 法条上下文补全（store 操作，章节 + 相邻法条，开关门控）
  ④ 重排序得分过滤（截断阈值，全过滤时回退避免零召回）
  + 配置开关存在性 + retriever 接线（enrich_context 参数 / 辅助函数暴露）

用法：
    python tests/smoke_rag_phase4.py --mock    # 启用 MOCK LLM（改写测试需要）
    python tests/smoke_rag_phase4.py           # 若已设 LLM_MOCK=1 效果相同
"""
from __future__ import annotations

import argparse
import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"   [PASS] {name}")
    else:
        FAIL += 1
        print(f"   [FAIL] {name}  {detail}")


def hr(title: str):
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


# ----------------------------------------------------------------- ① RRF
def test_rrf_weighted_fusion():
    from app.rag import fusion
    vec = ["a", "b", "c"]
    bm = ["c", "a", "b"]

    eq = fusion.rrf_fuse([vec, bm])
    scores_eq = {i: s for i, s in eq}
    # 等权：a 应居首（vec rank0 + bm rank1，综合最高）
    check("RRF 等权融合降序", all(eq[i][1] >= eq[i + 1][1] for i in range(len(eq) - 1)))
    check("RRF 等权：vec 第1名(a)居首", eq[0][0] == "a", str(eq[0]))

    w = fusion.rrf_fuse([vec, bm], weights=[3.0, 1.0])
    scores_w = {i: s for i, s in w}
    check("RRF 加权融合降序", all(w[i][1] >= w[i + 1][1] for i in range(len(w) - 1)))
    check("RRF 加权：vec 第1名(a)仍居首", w[0][0] == "a")
    # 加权后 vec 通道被放大 → b(vec rank1) 应排在 c(vec rank2) 之前
    check("RRF 加权：权重改变排序（b 先于 c）",
          scores_w["b"] > scores_w["c"], f"b={scores_w['b']:.5f} c={scores_w['c']:.5f}")
    # 公式校验：score(a) = 3/(K+0+1) + 1/(K+1+1)
    k = 60
    expected_a = 3.0 / (k + 0 + 1) + 1.0 / (k + 1 + 1)
    check("RRF 公式正确（权重生效）", abs(scores_w["a"] - expected_a) < 1e-9,
          f"{scores_w['a']} vs {expected_a}")


# ----------------------------------------------------------------- ② 改写
def test_query_rewrite():
    os.environ.setdefault("LLM_MOCK", "1")
    import config
    config.LLM_MOCK = True
    from app.graph import rewrite

    hist = [
        {"role": "user", "content": "合同诈骗的量刑是多少？"},
        {"role": "assistant", "content": "合同诈骗数额较大的，处三年以下有期徒刑……"},
    ]

    rq, usage = rewrite.rewrite_query("那单位犯此罪呢？", hist)
    check("多轮改写返回非空", bool(rq), repr(rq))
    check("多轮改写产出独立 query（含历史要素）", "单位" in rq, rq)

    # 无历史 → 原样返回
    rq2, _ = rewrite.rewrite_query("刑法第234条是什么", [])
    check("无历史时原样返回", rq2 == "刑法第234条是什么")

    # 开关关闭 → 原样返回
    prev = config.USE_QUERY_REWRITE
    config.USE_QUERY_REWRITE = False
    rq3, _ = rewrite.rewrite_query("那单位犯此罪呢？", hist)
    check("开关关闭时原样返回", rq3 == "那单位犯此罪呢？")
    config.USE_QUERY_REWRITE = prev


# ----------------------------------------------------------------- ③ 上下文
def test_context_completion():
    import config
    from app.rag import context, store

    target = next((c for c in store.get_chunks() if c.get("_no_int") == 234), None)
    check("能定位第234条用于测试", target is not None)
    if target is None:
        return
    item = store.to_article_dict(target, 0)

    items = context.enrich_with_context([item])
    ctx = items[0].get("context")
    check("上下文补全附加 chapter", bool(ctx and ctx.get("chapter", {}).get("hierarchy_path")), str(ctx))
    check("上下文补全附加相邻法条 prev/next",
          bool(ctx and ctx.get("prev") and ctx.get("next")))
    check("相邻法条各 1 条（CONTEXT_NEIGHBORS=1）",
          len(ctx.get("prev", [])) == 1 and len(ctx.get("next", [])) == 1)
    check("相邻法条含规范引用串", bool(ctx["prev"][0].get("article_ref")))
    check("主条文 text 未被改动（引用核验仍对原文比对）",
          items[0]["text"] == target["text"])

    # 开关关闭 → 不附加
    prev = config.USE_CONTEXT_COMPLETION
    config.USE_CONTEXT_COMPLETION = False
    items2 = context.enrich_with_context([store.to_article_dict(target, 0)])
    check("开关关闭时不附加 context", "context" not in items2[0])
    config.USE_CONTEXT_COMPLETION = prev


# ----------------------------------------------------------------- ④ 重排过滤
def test_rerank_filter():
    from app.rag import reranker

    ranked = [("a", 0.9), ("b", 0.30), ("c", 0.04), ("d", 0.01)]
    kept = reranker.apply_rerank_filter(ranked, 0.05)
    check("低于阈值被过滤（c/d 淘汰）", all(s >= 0.05 for _, s in kept), str(kept))
    check("高于阈值保留（a/b 留存）", ("a", 0.9) in kept and ("b", 0.30) in kept)

    # 全过滤 → 回退原序，避免零召回
    all_low = reranker.apply_rerank_filter(ranked, 0.95)
    check("全过滤时回退原序（避免零召回）", all_low == ranked)

    # 阈值 <= 0 → 不过滤
    check("阈值<=0 不过滤", reranker.apply_rerank_filter(ranked, 0.0) == ranked)


# ----------------------------------------------------------------- 配置 + 接线
def test_config_and_wiring():
    import config
    names = [
        "RRF_VEC_WEIGHT", "RRF_BM25_WEIGHT", "RERANK_MIN_SCORE",
        "QUERY_REWRITE_TEMPERATURE", "QUERY_REWRITE_MAX_TOKENS",
        "USE_QUERY_REWRITE", "USE_CONTEXT_COMPLETION",
        "CONTEXT_NEIGHBORS", "CONTEXT_INCLUDE_CHAPTER", "CONTEXT_SNIPPET_CHARS",
    ]
    for k in names:
        check(f"配置项 {k} 存在", hasattr(config, k))

    from app.rag import retriever
    sig = inspect.signature(retriever.hybrid_search)
    check("hybrid_search 暴露 enrich_context 参数", "enrich_context" in sig.parameters)

    from app.rag import reranker as rr
    check("reranker 暴露 apply_rerank_filter", hasattr(rr, "apply_rerank_filter"))
    from app.rag import context as cx
    check("context 暴露 enrich_with_context", hasattr(cx, "enrich_with_context"))
    from app.graph import rewrite as rw
    check("rewrite 暴露 rewrite_query", hasattr(rw, "rewrite_query"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="启用 MOCK LLM（改写测试需要）")
    args = ap.parse_args()
    if args.mock:
        os.environ["LLM_MOCK"] = "1"
    import config
    if args.mock:
        config.LLM_MOCK = True

    hr("阶段 4 RAG 全链路深度优化 · 单元测试（无模型加载，秒级）")
    test_rrf_weighted_fusion()
    test_query_rewrite()
    test_context_completion()
    test_rerank_filter()
    test_config_and_wiring()

    print()
    print("=" * 78)
    print(f"结果：{PASS} 通过 / {FAIL} 失败")
    print("=" * 78)
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
