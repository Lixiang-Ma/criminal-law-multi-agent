# -*- coding: utf-8 -*-
"""
类案检索功能 · 端到端验证脚本（验证用，非交付件）

验证三层"案例文字过多"防护与核心检索能力：
  1) 建库后 MCP 工具 case.search_precedents 能返回判例卡片；
  2) 判决摘要被截断到 CASE_JUDGMENT_SNIPPET（核心防长文本阀门）；
  3) 关联法条仅含 ≤452 的现行刑法条号（越界噪声已清洗）；
  4) 默认 top_k=CASE_TOP_K（少而精）；
  5) 主链路 retrieve 节点注入 case_precedents（grep 已确认，这里再跑一次工具通道对齐）。

用法：
  python tests/verify_case_search.py
（需先运行 build_case_index.py 建库；并用项目 .venv 运行）
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from app.graph import tools


def main() -> int:
    print("=" * 64)
    print("类案检索 · 端到端验证")
    print("=" * 64)

    query = "公司业务员伪造公章对外签订合同骗取对方当事人财物"
    print(f"\n[1] 调用工具 case.search_precedents（query={query!r}, top_k=3）...")
    # role 必传：RBAC 已收紧，匿名调用默认零权限（见 app/security/rbac.py）
    env, rec = tools.invoke(
        "case.search_precedents",
        {"query": query, "top_k": 3, "use_rerank": True, "include_scores": True},
        role="admin",
    )
    if not env.get("ok"):
        print("  ✗ 工具返回失败:", env.get("error"))
        return 1

    data = env["data"]
    items = data.get("items", [])
    print(f"  ✓ ok=True, total={data.get('total')}, 返回 {len(items)} 例")
    print(f"    策略: {data.get('strategy')}")
    print(f"    降级: {data.get('degraded') or '无'}")

    if not items:
        print("  ✗ 未返回任何判例（索引可能未建好）")
        return 1

    ok_trunc = True
    ok_articles = True
    for it in items:
        # 2) 摘要截断防护
        snip = it.get("judgment_snippet", "")
        if len(snip) > config.CASE_JUDGMENT_SNIPPET + 1:
            ok_trunc = False
            print(f"  ✗ 摘要超长：{it.get('case_id')} len={len(snip)} > {config.CASE_JUDGMENT_SNIPPET}")
        # 3) 法条号 ≤452
        for a in (it.get("law_articles") or []):
            if not (1 <= int(a) <= 452):
                ok_articles = False
                print(f"  ✗ 越界法条号：{it.get('case_id')} -> {a}")
        print(f"  - {it.get('case_id')} | {it.get('crime_type')} | 法条 {it.get('law_articles')} "
              f"| 摘要{len(snip)}字 | score={it.get('score')}")

    print(f"\n[2] 摘要截断防护 (≤{config.CASE_JUDGMENT_SNIPPET}字): {'✓' if ok_trunc else '✗'}")
    print(f"[3] 法条号 ≤452 清洗: {'✓' if ok_articles else '✗'}")

    # 4) 默认 top_k 行为：不传 top_k 时应为 CASE_TOP_K
    env2, _ = tools.invoke("case.search_precedents", {"query": query}, role="admin")
    default_n = len(env2.get("data", {}).get("items", []))
    print(f"\n[4] 默认 top_k 行为: 返回 {default_n} 例（期望 ≤{config.CASE_TOP_K}，少而精）")

    # 5) 主链路注入（工具通道已对齐 retrieve 节点调用）
    print(f"\n[5] 主链路注入对齐: retrieve 节点调用 case.search_precedents → state.case_precedents")
    print(f"    工具调用记录 ok={rec.get('ok')} attempts={rec.get('attempts')} "
          f"latency={rec.get('latency_ms')}ms")

    passed = ok_trunc and ok_articles and default_n <= config.CASE_TOP_K
    print("\n" + ("=" * 64))
    print(f"结果: {'全部通过 ✓' if passed else '存在失败项 ✗'}")
    print("=" * 64)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
