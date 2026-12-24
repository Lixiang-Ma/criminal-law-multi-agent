# -*- coding: utf-8 -*-
"""
P0 缺陷回归验证：#1 检索置信度量纲 / #2 条号正则误命中

纯离线：不加载 embedding / reranker 模型，不调 LLM，不连 Chroma。
用法：
    python tests/verify_fix_p0_1_2.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from app.graph.agents.router import RE_ARTICLE_NO, article_no_raw  # noqa: E402
from app.graph import tools  # noqa: E402
from app.rag import fusion, reranker  # noqa: E402

_OK = 0
_BAD = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global _OK, _BAD
    if cond:
        _OK += 1
        print(f"  [OK]   {name}")
    else:
        _BAD += 1
        print(f"  [FAIL] {name}  {extra}")


# ==========================================================================
print("\n=== #2 条号正则：应命中的合法条号 ===")
# ==========================================================================
POSITIVE = [
    ("第234条是什么", "234"),
    ("刑法第234条", "234"),
    ("刑法234条怎么判", "234"),
    ("《刑法》234条", "234"),
    ("第二百三十四条的具体内容", "二百三十四"),
    ("刑法第二百三十四条", "二百三十四"),
    ("《中华人民共和国刑法》第266条之一", "266"),
    ("第264条是什么", "264"),
    ("二百三十四条怎么判", "二百三十四"),   # 裸中文数字 ≥2 字，放行
    ("第十条规定", "十"),
]
for q, expect in POSITIVE:
    got = article_no_raw(q)
    check(f"命中 {q!r} → {expect}", got == expect, f"实际={got!r}")

# ==========================================================================
print("\n=== #2 条号正则：不应命中的口语量词（历史误判重灾区）===")
# ==========================================================================
NEGATIVE = [
    "合同里有三条风险点",
    "这个条款有两处矛盾",
    "共3条建议",
    "我整理了一条时间线",
    "注意以下五条规定",
    "有两个风险点，其中三条涉及资金",
    "请给出三条以内的结论",
    "这款产品有十条注意事项吗",   # 注意：裸"十条"是单字 → 不命中（改问"第十条"才命中）
]
for q in NEGATIVE:
    got = article_no_raw(q)
    check(f"不命中 {q!r}", got is None, f"误判为条号={got!r} → 会直达第{article_no_raw(q)}条")

# ==========================================================================
print("\n=== #1 量纲归一化：reranker 输出（logit / 概率）===")
# ==========================================================================
logits = {"a": 8.0, "b": -3.2, "c": 0.5}
norm = reranker.to_unit_interval(logits)
check("logit 全部越界 → 走 sigmoid", all(0.0 < v < 1.0 for v in norm.values()), str(norm))
check("logit 归一化后保序", norm["a"] > norm["c"] > norm["b"], str(norm))
check("sigmoid(8.0) ≈ 0.9997", abs(norm["a"] - 0.999665) < 1e-4, str(norm["a"]))

probs = {"a": 0.93, "b": 0.12, "c": 0.4}
norm2 = reranker.to_unit_interval(probs)
check("已在 [0,1] 的概率原样通过", norm2 == probs, str(norm2))

try:
    config.RERANK_SCORE_SPACE = "logit"
    n3 = reranker.to_unit_interval({"a": 0.9})
    check("显式 logit 模式：0.9 也被 sigmoid（≈0.711）", abs(n3["a"] - 0.71095) < 1e-4, str(n3))
finally:
    config.RERANK_SCORE_SPACE = "auto"

# ==========================================================================
print("\n=== #1 量纲归一化：RRF 分 ===")
# ==========================================================================
rrf = {"a": 2 / (config.RRF_K + 1), "b": 1 / (config.RRF_K + 1), "c": 1 / (config.RRF_K + 10)}
n_rrf = fusion.normalize_rrf(rrf, [1.0, 1.0])
check("双通道第 1 名 → 1.0", abs(n_rrf["a"] - 1.0) < 1e-6, str(n_rrf))
check("单通道第 1 名 → 0.5", abs(n_rrf["b"] - 0.5) < 1e-6, str(n_rrf))
check("RRF 归一化后全部落在 [0,1]", all(0.0 <= v <= 1.0 for v in n_rrf.values()), str(n_rrf))
check("归一化仅缩放、不改变排序",
      list(n_rrf.keys()) == sorted(rrf, key=lambda k: rrf[k], reverse=True), str(n_rrf))

# ==========================================================================
print("\n=== #1 置信度闸门：confidence_of 不再量纲错乱 ===")
# ==========================================================================
env_search = {"meta": {"tool": "law.search_articles"},
              "data": {"strategy": {"score_scale": "rerank"}}}
env_rrf = {"meta": {"tool": "law.search_articles"},
           "data": {"strategy": {"score_scale": "rrf"}}}

# 精确定位 → 1.0（确定性命中）
c = tools.confidence_of([{"score": 0.2}],
                        {"meta": {"tool": "law.get_article_by_number"}})
check("条号直取恒为 1.0", c == 1.0, str(c))

# rerank 生效：0.9 的高分应保持高置信（旧逻辑下 logit 会被 min(1.0, x) 截断成 1.0）
c = tools.confidence_of([{"score": 0.9, "score_scale": "rerank"}], env_search)
check("rerank 0.9 单条 → 0.765（含命中数因子 0.85）", abs(c - 0.765) < 1e-6, str(c))

c = tools.confidence_of([{"score": s, "score_scale": "rerank"} for s in (0.9, 0.8, 0.7)],
                        env_search)
check("rerank 0.9 三条 → 0.9（命中数满权重）", abs(c - 0.9) < 1e-6, str(c))

# rerank 关闭：归一化后的 RRF 第 1 名 1.0 → 折扣后 0.8，不应再被判成"低置信"
c = tools.confidence_of([{"score": 1.0, "score_scale": "rrf"}], env_rrf)
check("RRF 归一化首条 → 0.68，高于 RETRIEVAL_MIN_SCORE=0.30",
      c > config.RETRIEVAL_MIN_SCORE, f"conf={c}")

# 遗留 rerank logit 8.0：旧逻辑 min(1.0, 8*0.85)=1.0，现在应被压回 [0,1]
c_logit = tools.confidence_of([{"score": 8.0}], env_search)
check("遗留 logit 8.0 → 压回 [0,1] 而非溢出成 1.0", 0.0 < c_logit < 1.0, f"conf={c_logit}")

# 浏览模式无分 → 中性值
c_none = tools.confidence_of([{"article_id": "art_1"}], env_search)
check("无分（浏览模式）→ 0.6", abs(c_none - 0.6) < 1e-6, str(c_none))

# 空结果
check("空召回 → 0.0", tools.confidence_of([], env_search) == 0.0)

# 真正不相关：rerank 归一化后 0.02 → 应低于阈值触发闸门
c_low = tools.confidence_of([{"score": 0.02, "score_scale": "rerank"}], env_search)
check("rerank 0.02 仍正确判为低置信", c_low < config.RETRIEVAL_MIN_SCORE, f"conf={c_low}")

# ==========================================================================
print("\n=== #1 产生侧：pipeline 输出的 score 恒为 [0,1] 且带量纲标记 ===")
# ==========================================================================
# 【为什么测这里】消费侧无法凭数值区分"归一化后的 0.016"与"RRF 原始分 0.016"
# （两者都落在 [0,1]），所以根治必须在产生侧。这里用桩件替换 reranker，
# 验证法条/判例共用的公共管线确实吐出同量纲的分数。
import app.rag.pipeline as pipeline  # noqa: E402

_orig_rerank = reranker.rerank
VEC = [("a", 0.91), ("b", 0.83), ("c", 0.70), ("d", 0.55)]
BM = [("b", 9.0), ("a", 7.5), ("e", 6.0), ("c", 4.0)]

try:
    # 场景 A：模型吐 logit（6.0 / 4.0 / 2.0 / 1.0）
    reranker.rerank = lambda q, docs, top_k: [
        (aid, 6.0 - 2.0 * i) for i, (aid, _) in enumerate(docs)
    ][:top_k]
    ids, vs, bs, rrf_s, rr_s, norm, scale, deg, tm = pipeline.fuse_and_rerank(
        "盗窃", VEC, BM, 3, True, True, get_doc_text=lambda a: "条文原文"
    )
    check("rerank 生效 → score_scale=rerank", scale == "rerank", scale)
    check("rerank 原始 logit 保留在审计字段", rr_s and max(rr_s.values()) >= 1.0, str(rr_s))
    check("对外 score 全部落在 [0,1]", all(0.0 <= v <= 1.0 for v in norm.values()), str(norm))
    check("对外 score 高于阈值 0.30（强相关，不应误判低置信）",
          max(norm.values()) > config.RETRIEVAL_MIN_SCORE, str(norm))
    check("排序由 rerank 决定", ids[0] == "a", str(ids))

    # 场景 B：rerank 不可用（返回 None）→ 回退 RRF，归一化后第 1 名 = 1.0
    reranker.rerank = lambda q, docs, top_k: None
    ids, vs, bs, rrf_s, rr_s, norm, scale, deg, tm = pipeline.fuse_and_rerank(
        "盗窃", VEC, BM, 3, True, True, get_doc_text=lambda a: "条文原文"
    )
    check("rerank 降级 → score_scale=rrf", scale == "rrf", scale)
    check("降级标记已进入 degraded", "rerank_unavailable_fallback_rrf" in deg, str(deg))
    # 双通道均列前 2 名 → 归一化后应接近 1.0，而不是停留在 RRF 原始量级 0.03
    check("RRF 原始分 {:.5f} 归一化到 {:.4f}（旧 bug 的关键值）".format(
              max(rrf_s.values()), max(norm.values())),
          max(norm.values()) > 0.9, f"norm={norm}")
    c_rrf = tools.confidence_of(
        [{"score": norm[ids[0]], "score_scale": scale},
         {"score": norm[ids[1]], "score_scale": scale}], env_rrf)
    check("关闭 rerank 时首条置信 {:.3f} > 阈值 0.30（不再必然转人工）".format(c_rrf),
          c_rrf > config.RETRIEVAL_MIN_SCORE, f"conf={c_rrf}")

    # 场景 C：rerank 判定全部不相关（负 logit）→ 归一化后应低于阈值，闸门照常生效
    reranker.rerank = lambda q, docs, top_k: [(aid, -4.0) for aid, _ in docs][:top_k]
    ids, vs, bs, rrf_s, rr_s, norm, scale, deg, tm = pipeline.fuse_and_rerank(
        "盗窃", VEC, BM, 3, True, True, get_doc_text=lambda a: "条文原文"
    )
    check("全不相关时归一化分 ≈ 0.018 < 阈值（低置信闸门仍有效）",
          max(norm.values()) < config.RETRIEVAL_MIN_SCORE, str(norm))
finally:
    reranker.rerank = _orig_rerank

# ==========================================================================
print("\n=== #2 端到端：误判样本不再进入 precise_article 直达路径 ===")
# ==========================================================================
from app.graph.agents.retrieve import _plan_by_rule  # noqa: E402

for q in NEGATIVE:
    plan = _plan_by_rule({"user_query": q, "query_type_hint": "precise_article"})
    check(f"{q!r} 未走条号直达", plan["tool"] != "law.get_article_by_number",
          f"实际走 {plan['tool']} → {plan['params']}")

plan = _plan_by_rule({"user_query": "刑法第二百三十四条是什么",
                      "query_type_hint": "precise_article"})
check("合法条号仍走直达 → 第234条",
      plan["tool"] == "law.get_article_by_number" and plan["params"]["article_no"] == 234,
      str(plan))

plan = _plan_by_rule({"user_query": "《刑法》第266条之一规定什么",
                      "query_type_hint": "precise_article"})
check("条号变体解析正确 → 第266条之一",
      plan["params"].get("article_no") == 266 and plan["params"].get("variant") == "之一",
      str(plan))

print(f"\n{'=' * 60}\n通过 {_OK} 项，失败 {_BAD} 项\n{'=' * 60}")
sys.exit(1 if _BAD else 0)
