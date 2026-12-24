# -*- coding: utf-8 -*-
"""
analyze 节点「思考开 vs 思考关」A/B 对照实验

目的：抬预算能解决截断问题，但如果关掉思考也能保住输出质量，
      就能同时省下 ~60% token 与一半延迟。本工具用【真实 analyze prompt】
      对同一输入跑两遍，回答：关掉思考后，研判质量会不会下降？

评估维度（都是可程序化判定的硬指标，不靠主观打分）：
  1. JSON 是否合法、是否被截断
  2. 8 个顶层字段是否齐全
  3. 引用真伪：legal_basis 里的 article_id 是否都落在本轮召回集（伪造引用 = 严重缺陷）
  4. 四要件完整度：每个候选罪名的 主体/主观方面/客体/客观方面 是否都非空
  5. 风险等级取值是否合法
  6. 量刑参考是否照录法条原文（而非凭经验预测）
  7. token 开销与耗时

用法：
    python tests/diag_analyze_thinking_ab.py
注意：真实调用 DeepSeek（6 次，约 3~5 分钟）+ 本地向量检索（冷加载约 30s）。
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import httpx  # noqa: E402
from openai import OpenAI  # noqa: E402
from app.graph import prompts, scenarios  # noqa: E402

REQUIRED_KEYS = [
    "fact_summary", "candidate_charges", "legal_basis", "sentencing_reference",
    "compliance_advice", "uncertainties", "risk_level", "risk_reason",
]
ELEMENTS = ["主体", "主观方面", "客体", "客观方面"]

# 三个难度递进的真实咨询：单罪名 → 单位犯罪 → 多罪名竞合
QUERIES = [
    "公司财务人员挪用客户预付款 80 万元炒股，三个月后归还，是否构成犯罪？会判几年？",
    "公司为降低税负，让关联公司为自己虚开增值税专用发票，税额 60 万元，会有什么刑事风险？",
    "互联网公司技术员工爬取并倒卖平台用户手机号和身份证信息 3 万条，公司和个人分别可能涉及哪些罪名？",
]


def _build_state(query: str, law_items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "user_query": query,
        "retrieved_articles": law_items,
        "adversarial_summary": {
            "consensus": ["存在利用职务便利处置本单位资金的行为外观"],
            "divergences": ["入罪标准与时点存争议", "退赃/补缴对量刑的影响幅度存争议"],
            "focus_for_analysis": ["明确入罪路径与数额标准", "说明事后补救对量刑的影响"],
            "divergence_score": 0.35,
        },
    }


def _calls(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except Exception:
        return False


def evaluate(data: Dict[str, Any], known_ids: set) -> Dict[str, Any]:
    """对一份研判 JSON 做程序化体检。"""
    missing = [k for k in REQUIRED_KEYS if not data.get(k)]
    basis = [b for b in (data.get("legal_basis") or []) if isinstance(b, dict)]
    basis_ids = [b.get("article_id") for b in basis if b.get("article_id")]
    fake = [i for i in basis_ids if i not in known_ids]

    charges = [c for c in (data.get("candidate_charges") or []) if isinstance(c, dict)]
    elem_full = 0
    for c in charges:
        e = c.get("elements") or {}
        if all(str(e.get(k, "")).strip() for k in ELEMENTS):
            elem_full += 1

    sent = str(data.get("sentencing_reference") or "")
    sent_cited = bool(re.search(r"有期徒刑|拘役|管制|罚金|没收财产|无量刑条文", sent))
    risk = data.get("risk_level")

    return {
        "缺字段": missing,
        "候选罪名数": len(charges),
        "四要件齐全的罪名数": elem_full,
        "引用条数": len(basis_ids),
        "伪造引用": fake,
        "风险等级": risk,
        "风险等级合法": risk in {"high", "medium", "low"},
        "量刑照录法条": sent_cited,
        "整改建议条数": len(data.get("compliance_advice") or []),
        "存疑事项条数": len(data.get("uncertainties") or []),
        "正文字符数": len(json.dumps(data, ensure_ascii=False)),
    }


def run(client, system: str, user: str, thinking_off: bool) -> Dict[str, Any]:
    extra = {"extra_body": {"thinking": {"type": "disabled"}}} if thinking_off else {}
    t0 = time.time()
    try:
        resp = client.chat.completions.create(
            model=config.DEEPSEEK_MODEL,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            temperature=config.LLM_TEMPERATURE_ANALYZE,
            max_tokens=config.LLM_MAX_TOKENS_ANALYZE,
            response_format={"type": "json_object"},
            **extra,
        )
    except Exception as e:
        return {"_error": f"{type(e).__name__}: {str(e)[:160]}"}

    msg = resp.choices[0].message
    content = getattr(msg, "content", None) or ""
    u = resp.usage
    det = getattr(u, "completion_tokens_details", None)
    r_tok = getattr(det, "reasoning_tokens", None) if det else 0
    out = {
        "finish": resp.choices[0].finish_reason,
        "json_合法": bool(content) and _calls(content),
        "completion": u.completion_tokens,
        "思考tokens": r_tok or 0,
        "正文tokens": (u.completion_tokens - (r_tok or 0)),
        "prompt": u.prompt_tokens,
        "秒": round(time.time() - t0, 1),
        "_content": content,
    }
    return out


def main() -> None:
    client = OpenAI(
        api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL,
        timeout=config.DEEPSEEK_TIMEOUT,
        http_client=httpx.Client(trust_env=config.DEEPSEEK_TRUST_ENV,
                                 timeout=config.DEEPSEEK_TIMEOUT),
    )

    from app.rag import retriever  # 本地模型，冷加载较慢

    rows = []
    for qi, query in enumerate(QUERIES, 1):
        print(f"\n{'=' * 74}\n[{qi}/{len(QUERIES)}] {query}")
        hits = retriever.hybrid_search(query, top_k=5)
        law_items = [it for it in hits["items"] if it.get("doc_type") != "判例"]
        known_ids = {it["article_id"] for it in law_items}
        print(f"    召回 {len(law_items)} 条法条: "
              f"{sorted(int(i.split('_')[1]) for i in known_ids if i.startswith('art_'))}")

        state = _build_state(query, law_items)
        user = prompts.build_analysis_user(state)
        system = scenarios.get_analyze_system(
            scenarios.resolve_scenario(None, "analysis", None, query)
        )

        for label, off in (("思考开", False), ("思考关", True)):
            r = run(client, system, user, off)
            if r.get("_error"):
                print(f"    {label}: 请求失败 {r['_error']}")
                continue
            if r["json_合法"]:
                ev = evaluate(json.loads(r["_content"]), known_ids)
            else:
                ev = {"缺字段": ["<JSON 非法，无法评估>"], "候选罪名数": 0,
                      "四要件齐全的罪名数": 0, "引用条数": 0, "伪造引用": [],
                      "风险等级": None, "风险等级合法": False,
                      "量刑照录法条": False, "整改建议条数": 0,
                      "存疑事项条数": 0, "正文字符数": 0}
            r.update(ev)
            r.pop("_content", None)
            rows.append({"query_i": qi, "mode": label, **r})
            print(f"    {label}: {r['finish']} | JSON {r['json_合法']} | "
                  f"罪名 {r['候选罪名数']}（四要件齐全 {r['四要件齐全的罪名数']}）| "
                  f"引用 {r['引用条数']}（伪造 {len(r['伪造引用'])}）| "
                  f"risk={r['风险等级']} | {r['completion']} tok "
                  f"(思考 {r['思考tokens']}) | {r['秒']}s")
            if r["缺字段"]:
                print(f"              缺字段: {r['缺字段']}")
            if r["伪造引用"]:
                print(f"              伪造引用: {r['伪造引用']}")

    print(f"\n{'=' * 74}\n汇总")
    for qi in range(1, len(QUERIES) + 1):
        a = next((r for r in rows if r["query_i"] == qi and r["mode"] == "思考开"), None)
        b = next((r for r in rows if r["query_i"] == qi and r["mode"] == "思考关"), None)
        if not a or not b:
            continue
        print(f"  Q{qi}  总token {a['completion'] + a['prompt']} → {b['completion'] + b['prompt']} "
              f"| 耗时 {a['秒']}s → {b['秒']}s "
              f"| 罪名 {a['候选罪名数']}→{b['候选罪名数']} "
              f"| 四要件齐全 {a['四要件齐全的罪名数']}→{b['四要件齐全的罪名数']} "
              f"| 伪造引用 {len(a['伪造引用'])}→{len(b['伪造引用'])}")
    Path(__file__).with_name("_ab_result.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n明细已写入 tests/_ab_result.json")


if __name__ == "__main__":
    main()
