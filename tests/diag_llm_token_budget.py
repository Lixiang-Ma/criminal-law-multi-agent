# -*- coding: utf-8 -*-
"""
LLM 输出预算体检工具 —— 专治「max_tokens 截断且未产出内容」

背景：本项目接入的模型（deepseek-v4-flash）实际是【思考型】模型，
响应里带 reasoning_content，**思考 token 与正文 token 共用同一个 max_tokens 预算**。
一旦某轮思考过长（实测 1300~3000+ tokens 波动），正文一个字都没开始生成就被截断，
表现为 finish_reason=length + content 为空，且【同参数时好时坏】（取决于思考长度）。
本工具用真实 API 复测某个预算值的实际表现，答复三件事：
  1. 该预算下能否稳定产出正文；
  2. 思考消耗占了多少预算（reasoning_tokens / completion_tokens）；
  3. 正文是否为合法 JSON（截断会导致 JSON 不闭合）。

用法：
    python tests/diag_llm_token_budget.py              # 测 ANALYSIS 现网配置，各 2 次
    python tests/diag_llm_token_budget.py 3000 6000 8000
注意：会真实调用 DeepSeek 并产生费用，每次调用约 15~30 秒。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from app.graph import prompts, scenarios  # noqa: E402

# ---------------------------------------------------------------- 构造等价入参
# 5 条法条 + 1 份判例 + 控辩焦点，规模对齐线上真实 analyze 请求
_ARTICLES = [
    (234, "第二百三十四条", "故意伤害他人身体的，处三年以下有期徒刑、拘役或者管制。犯前款罪，致人重伤的，"
          "处三年以上十年以下有期徒刑；致人死亡或者以特别残忍手段致人重伤造成严重残疾的，"
          "处十年以上有期徒刑、无期徒刑或者死刑。本法另有规定的，依照规定。"),
    (264, "第二百六十四条", "盗窃公私财物，数额较大的，或者多次盗窃、入户盗窃、携带凶器盗窃、扒窃的，"
          "处三年以下有期徒刑、拘役或者管制，并处或者单处罚金；数额巨大或者有其他严重情节的，"
          "处三年以上十年以下有期徒刑，并处罚金；数额特别巨大或者有其他特别严重情节的，"
          "处十年以上有期徒刑或者无期徒刑，并处罚金或者没收财产。"),
    (271, "第二百七十一条", "公司、企业或者其他单位的人员，利用职务上的便利，将本单位财物非法占为己有，"
          "数额较大的，处五年以下有期徒刑或者拘役；数额巨大的，处五年以上有期徒刑，"
          "可以并处没收财产。国有公司、企业或者其他国有单位中从事公务的人员和国有公司、"
          "企业或者其他国有单位委派到非国有公司、企业以及其他单位从事公务的人员有前款行为的，"
          "依照本法第三百八十二条、第三百八十三条的规定定罪处罚。"),
    (272, "第二百七十二条", "公司、企业或者其他单位的工作人员，利用职务上的便利，挪用本单位资金归个人使用"
          "或者借贷给他人，数额较大、超过三个月未还的，或者虽未超过三个月，但数额较大、进行营利活动的，"
          "或者进行非法活动的，处三年以下有期徒刑或者拘役；挪用本单位资金数额巨大的，"
          "或者数额较大不退还的，处三年以上十年以下有期徒刑。"),
    (266, "第二百六十六条", "诈骗公私财物，数额较大的，处三年以下有期徒刑、拘役或者管制，并处或者单处罚金；"
          "数额巨大或者有其他严重情节的，处三年以上十年以下有期徒刑，并处罚金；"
          "数额特别巨大或者有其他特别严重情节的，处十年以上有期徒刑或者无期徒刑，"
          "并处罚金或者没收财产。本法另有规定的，依照规定。"),
]


def _build_state() -> dict:
    law_items = [
        {"article_id": f"art_{no}", "article_no": no, "article_ref": ref, "text": text,
         "hierarchy_path": "第二编 分则 / 第五章 侵犯财产罪", "doc_type": "法条"}
        for no, ref, text in _ARTICLES
    ]
    precedents = [{
        "case_id": "case-0001", "doc_type": "判例", "crime_type": "挪用资金罪",
        "fact": "被告人利用担任财务主管的职务便利，将本单位资金 120 万元转入个人证券账户进行营利活动，"
                "三个月内未归还。法院认定构成挪用资金罪，判处有期徒刑二年，缓刑三年。" * 3,
        "judgment": "依照《中华人民共和国刑法》第二百七十二条之规定，判处有期徒刑二年，缓刑三年。",
    }]
    return {
        "user_query": "公司财务人员挪用客户预付款 80 万元炒股，三个月后归还，是否构成犯罪？会判几年？",
        "retrieved_articles": law_items + precedents,
        "adversarial_summary": {
            "consensus": ["存在利用职务便利挪用本单位资金的行为外观", "资金已归还但超过三个月"],
            "divergences": ["是否属于“归个人使用进行营利活动”影响入罪标准与时点",
                            "归还行为对量刑的影响幅度存争议"],
            "focus_for_analysis": ["明确挪用资金罪的入罪路径与数额标准", "说明退赃对量刑的影响"],
            "divergence_score": 0.35,
        },
    }


def main() -> None:
    budgets = [int(x) for x in sys.argv[1:]] or [config.LLM_MAX_TOKENS_ANALYZE] * 2

    state = _build_state()
    user = prompts.build_analysis_user(state)
    system = scenarios.get_analyze_system(
        scenarios.resolve_scenario(None, "analysis", None, state["user_query"])
    )
    print(f"model={config.DEEPSEEK_MODEL}")
    print(f"prompt = system {len(system)} 字 + user {len(user)} 字 "
          f"（约 {int((len(system) + len(user)) * 0.7)} tokens）\n")

    import httpx
    from openai import OpenAI

    client = OpenAI(
        api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL,
        timeout=config.DEEPSEEK_TIMEOUT,
        http_client=httpx.Client(trust_env=config.DEEPSEEK_TRUST_ENV,
                                 timeout=config.DEEPSEEK_TIMEOUT),
    )

    for mt in budgets:
        t0 = time.time()
        try:
            resp = client.chat.completions.create(
                model=config.DEEPSEEK_MODEL,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                temperature=config.LLM_TEMPERATURE_ANALYZE,
                max_tokens=mt,
                response_format={"type": "json_object"},
            )
        except Exception as e:
            print(f"[max_tokens={mt}] 请求异常: {type(e).__name__}: {e}\n")
            continue
        ch, msg = resp.choices[0], resp.choices[0].message
        content = getattr(msg, "content", None) or ""
        reasoning = getattr(msg, "reasoning_content", None) or ""
        u = getattr(resp, "usage", None)
        r_tokens = getattr(getattr(u, "completion_tokens_details", None),
                           "reasoning_tokens", None) or 0
        comp = getattr(u, "completion_tokens", 0) or 0
        verdict = "正文为空❌" if not content else (
            "JSON 合法✅" if _loads(content) else "JSON 被截断❌")
        print(f"[max_tokens={mt}] finish_reason={ch.finish_reason} | {verdict}")
        print(f"    completion={comp}（其中思考 {r_tokens}，占比 {r_tokens * 100 // max(comp, 1)}%）"
              f" | 正文 {len(content)} 字 | 思考 {len(reasoning)} 字 | {time.time() - t0:.1f}s\n")


def _loads(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except Exception:
        return False


if __name__ == "__main__":
    main()
