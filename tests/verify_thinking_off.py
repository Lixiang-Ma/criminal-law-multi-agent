# -*- coding: utf-8 -*-
"""
验证「全局关闭思考 + 预算回落」是否真的生效（走项目真实代码路径 llm.chat_json）

检查四件事：
  1. 思考已关闭：usage["reasoning_tokens"] == 0（本模型思考时会 > 0）
  2. 回落后的预算够用：finish_reason 为 stop、JSON 合法、8 个字段齐全
  3. 引用未退化：legal_basis 的 article_id 全部落在本轮召回集
  4. 耗时与 token 回落到预期量级（思考开启时约 36~78s）

用法：
    python tests/verify_thinking_off.py
注意：真实调用 DeepSeek（2 次，约 30 秒）+ 本地向量检索。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from app.graph import llm, prompts, scenarios  # noqa: E402

REQUIRED_KEYS = [
    "fact_summary", "candidate_charges", "legal_basis", "sentencing_reference",
    "compliance_advice", "uncertainties", "risk_level", "risk_reason",
]

QUERIES = [
    "公司财务人员挪用客户预付款 80 万元炒股，三个月后归还，是否构成犯罪？会判几年？",
    "互联网公司技术员工爬取并倒卖平台用户手机号和身份证信息 3 万条，公司和个人分别可能涉及哪些罪名？",
]

ok = fail = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}" + (f" — {detail}" if detail else ""))
    else:
        fail += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def main() -> None:
    from app.rag import retriever

    print(f"model={config.DEEPSEEK_MODEL} | LLM_THINKING={config.LLM_THINKING} "
          f"| ANALYZE 预算={config.LLM_MAX_TOKENS_ANALYZE}\n")

    for qi, query in enumerate(QUERIES, 1):
        print(f"=== Q{qi} {query[:30]}...")
        hits = retriever.hybrid_search(query, top_k=5)
        law_items = [it for it in hits["items"] if it.get("doc_type") != "判例"]
        known_ids = {it["article_id"] for it in law_items}
        print(f"    召回法条号: {sorted(it['article_no'] for it in law_items)}")

        state = {
            "user_query": query,
            "retrieved_articles": law_items,
            "adversarial_summary": {"consensus": [], "divergences": [],
                                    "focus_for_analysis": [], "divergence_score": 0.35},
        }
        user = prompts.build_analysis_user(state)
        system = scenarios.get_analyze_system(
            scenarios.resolve_scenario(None, "analysis", None, query))

        t0 = time.time()
        data, usage = llm.chat_json(
            system, user,
            temperature=config.LLM_TEMPERATURE_ANALYZE,
            max_tokens=config.LLM_MAX_TOKENS_ANALYZE,
            tag="analysis", required_keys=["candidate_charges", "legal_basis"],
        )
        elapsed = time.time() - t0

        check(f"Q{qi} 思考已关闭（reasoning_tokens=0）",
              usage.get("reasoning_tokens", 0) == 0,
              f"reasoning={usage.get('reasoning_tokens')} completion={usage.get('completion_tokens')}")
        check(f"Q{qi} 输出未被截断（completion < 预算）",
              usage.get("completion_tokens", 0) < config.LLM_MAX_TOKENS_ANALYZE,
              f"{usage.get('completion_tokens')}/{config.LLM_MAX_TOKENS_ANALYZE}")
        missing = [k for k in REQUIRED_KEYS if not data.get(k)]
        check(f"Q{qi} 8 个顶层字段齐全", not missing, f"缺 {missing}" if missing else "")

        basis = [b for b in (data.get("legal_basis") or []) if isinstance(b, dict)]
        ids = [b.get("article_id") for b in basis if b.get("article_id")]
        fake = [i for i in ids if i not in known_ids]
        check(f"Q{qi} 无伪造引用", not fake, f"伪造 {fake}" if fake else f"引用 {len(ids)} 条")

        charges = [c for c in (data.get("candidate_charges") or []) if isinstance(c, dict)]
        check(f"Q{qi} 产出候选罪名", len(charges) > 0, f"{len(charges)} 个")
        check(f"Q{qi} risk_level 合法", data.get("risk_level") in {"high", "medium", "low"},
              str(data.get("risk_level")))
        check(f"Q{qi} 耗时 < 20s", elapsed < 20, f"{elapsed:.1f}s")
        print(f"    合计 token={usage.get('total_tokens')} 耗时={elapsed:.1f}s\n")

    print("=" * 60)
    print(f"通过 {ok} 项，失败 {fail} 项")
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
