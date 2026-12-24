# -*- coding: utf-8 -*-
"""
离线复现：为什么"候选罪名引用的条号不在召回集"这一条 fatal 必然出现，
        以及 analyze 节点的旧清洗（只查 article_id）为什么对它无效。

不需要 LLM / 向量库，只用 validate._program_check（闸门 A）做确定性判定。

【注意】本脚本【绕过】analyze 节点，直接把原始研判 JSON 喂给闸门 A，
因此它演示的是"未清洗输入 → 必然 fatal"的机理，修复后仍会复现该结果。
修复后的端到端行为请跑 tests/verify_citations_pipeline.py（analyze 出口清洗后
同一输入变为 95 分通过）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.graph.agents.validate import _program_check, _score, RE_CITE  # noqa: E402

# ---- 模拟本轮召回集：只有 第205条 与 第205条之一 ----
ARTICLES = [
    {"article_id": "art_205", "article_no": 205, "article_ref": "第二百零五条",
     "text": "虚开增值税专用发票或者虚开用于骗取出口退税、抵扣税款的其他发票的，"
             "处三年以下有期徒刑或者拘役，并处罚金……"},
    {"article_id": "art_205_1", "article_no": 205, "article_ref": "第二百零五条之一",
     "variant": "之一",
     "text": "虚开本法第二百零五条规定以外的其他发票，情节严重的，处二年以下有期徒刑……"},
]

# ---- 模拟 LLM 研判输出（与用户贴出的 risk_reason 一致）----
ANALYSIS = {
    "fact_summary": "公司让关联公司为自己虚开增值税专用发票，税额 60 万元。",
    "candidate_charges": [{
        "charge": "虚开增值税专用发票、用于骗取出口退税、抵扣税款发票罪",
        "article_id": "art_205",          # ✅ analyze 核验通过（在召回集内）
        "article_ref": "第201条",          # ❌  hallucinated ref：analyze 从不校验 ref
        "elements": {"主体": "公司可构成单位犯罪", "主观方面": "故意事实不明",
                     "客体": "发票管理秩序", "客观方面": "事实不足以判断"},
        "conclusion": "依现有信息无法认定",
        "reasoning": "主观故意与税款损失数额的事实材料不足",
    }],
    "legal_basis": [{"article_id": "art_205", "article_no": 205,
                     "article_ref": "第二百零五条", "point": "界定构成要件与法定刑"}],
    "sentencing_reference": "第二百零五条规定了三年以下有期徒刑、十年以上有期徒刑、无期徒刑。",
    "compliance_advice": ["固定发票与资金流证据", "内部自查"],
    "uncertainties": ["主观故意证据不足"],
    "risk_level": "high",
    "risk_reason": "虚开增值税专用发票、用于骗取出口退税、抵扣税款发票罪的法定刑包含"
                   "十年以上有期徒刑、无期徒刑，且单位犯罪可追究直接负责的主管人员和"
                   "其他直接责任人员的刑事责任，属于重罪范畴；现有信息虽不足以认定犯罪，"
                   "但一旦查实可能面临重刑风险，故风险等级为high。",
}


def main() -> None:
    print("=" * 76)
    print("A. C1 正则实际扫到的条号（来自 _flatten_analysis 拼出的自然语言文本）")
    print("=" * 76)
    state = {"analysis": ANALYSIS, "retrieved_articles": ARTICLES}
    issues = _program_check(state)

    # 复算一遍让人看清命中来源
    import re
    text = "\n".join([
        ANALYSIS["fact_summary"],
        f"{ANALYSIS['candidate_charges'][0]['charge']} "
        f"{ANALYSIS['candidate_charges'][0]['article_ref']} "
        f"{ANALYSIS['candidate_charges'][0]['conclusion']} "
        f"{ANALYSIS['candidate_charges'][0]['reasoning']}",
        *[str(v) for v in ANALYSIS["candidate_charges"][0]["elements"].values()],
        "第二百零五条 界定构成要件与法定刑",
        ANALYSIS["sentencing_reference"],
        *ANALYSIS["compliance_advice"],
        *ANALYSIS["uncertainties"],
        ANALYSIS["risk_reason"],
    ])
    cited = sorted(str(x) for x in {
        int(m.group(1)) if m.group(1).isdigit() else m.group(1)
        for m in RE_CITE.finditer(text)})
    known = sorted(str(a["article_no"]) for a in ARTICLES)
    print(f"   正文提取到的条号集合 : {cited}")
    print(f"   召回集条号集合       : {known}")
    print(f"   差集（判定为编造）   : {sorted(set(cited) - set(known))}")

    print()
    print("=" * 76)
    print("B. 闸门 A 判定结果")
    print("=" * 76)
    for i in issues:
        print(f"   [{i['level']:5}] {i['check']}  {i['problem']}")
        print(f"          位置={i['location']}")
    score, passed = _score(issues)
    print(f"\n   score={score}  passed={passed}")
    print(f"   注：存在 fatal → validate_node 里 fatal_early=True → 闸门 B（LLM 语义校验）被整体跳过")
    print(f"       所以最终报告里的 checked 只有 {['C1','C2','C5','C7']}")

    print()
    print("=" * 76)
    print("C. 对照：analyze 节点现有清洗动作覆盖到的字段 vs 未覆盖的字段")
    print("=" * 76)
    rows = [
        ("legal_basis[].article_id", "✅ verify_citations 逐条比对", "结构化、被洗净"),
        ("candidate_charges[].article_id", "✅ 不在 known 则置空", "结构化、被洗净"),
        ("candidate_charges[].article_ref", "❌ 从不校验，原样透传", "被 _flatten_analysis 拼进文本 → C1 必命中"),
        ("sentencing_reference", "❌ 从不校验，原样透传", "同上"),
        ("risk_reason / advice / uncertainties", "❌ 从不校验，原样透传", "同上"),
        ("elements.* 四要件说明", "❌ 从不校验，原样透传", "同上"),
    ]
    for a, b, c in rows:
        print(f"   {a:<38} {b:<26} {c}")

    print()
    print("=" * 76)
    print("D. 对照：把 article_ref 按召回集校正后，同一份输入的表现")
    print("=" * 76)
    fixed = {
        **ANALYSIS,
        "candidate_charges": [{**ANALYSIS["candidate_charges"][0],
                              "article_ref": "第二百零五条"}],
    }
    issues2 = _program_check({"analysis": fixed, "retrieved_articles": ARTICLES})
    score2, passed2 = _score(issues2)
    print(f"   issues={[i['check'] for i in issues2]}  score={score2}  passed={passed2}")


if __name__ == "__main__":
    main()
