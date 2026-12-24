# -*- coding: utf-8 -*-
"""
验证 ①公共引用模块 + ②analyze 出口全文清洗 的正确性与健壮性

用法：
    python tests/verify_citations_pipeline.py

不依赖 LLM / 向量库：analyze 节点的 LLM 调用被打桩，validate 只跑确定性闸门 A。
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"   [PASS] {name}")
    else:
        FAIL += 1
        print(f"   [FAIL] {name}  {detail}")


def hr(t: str):
    print(f"\n{'=' * 74}\n{t}\n{'=' * 74}")


# --------------------------------------------------------------------------
# 事实域夹具：第205条 / 第205条之一 / 第234条
# --------------------------------------------------------------------------
ARTICLES: List[Dict[str, Any]] = [
    {"article_id": "art_205", "article_no": 205, "article_ref": "第二百零五条",
     "doc_type": "法条",
     "text": "虚开增值税专用发票或者虚开用于骗取出口退税、抵扣税款的其他发票的，"
             "处三年以下有期徒刑或者拘役，并处罚金。"},
    {"article_id": "art_205_1", "article_no": 205, "article_ref": "第二百零五条",
     "variant": "之一", "doc_type": "法条",
     "text": "虚开本法第二百零五条规定以外的其他发票，情节严重的，处二年以下有期徒刑。"},
    {"article_id": "art_234", "article_no": 234, "article_ref": "第二百三十四条",
     "doc_type": "法条", "text": "故意伤害他人身体的，处三年以下有期徒刑、拘役或者管制。"},
]

# 用户反馈中那份"自相矛盾"的研判：article_id 合法但 article_ref 是第201条，
# 且第201条 还出现在 sentencing_reference / risk_reason 里
POISONED: Dict[str, Any] = {
    "fact_summary": "公司让关联公司虚开增值税专用发票，税额 60 万元。",
    "candidate_charges": [
        {"charge": "虚开增值税专用发票罪", "article_id": "art_205",
         "article_ref": "第201条", "elements": {"主观方面": "故意事实不明"},
         "conclusion": "依现有信息无法认定", "reasoning": "主观故意证据不足"},
        {"charge": "逃税罪", "article_id": "art_9999", "article_ref": "第二百零一条",
         "elements": {}, "conclusion": "可能构成", "reasoning": "肯定构成，毫无疑问"},
    ],
    "legal_basis": [{"article_id": "art_205", "article_no": 205,
                     "article_ref": "第201条", "point": "界定构成要件与法定刑"}],
    "sentencing_reference": "第二百零五条规定法定刑；另参见第二百零一条。",
    "compliance_advice": ["固定证据", "参见第201条另行评估"],
    "uncertainties": ["主观故意证据不足"],
    "risk_level": "high",
    "risk_reason": "法定刑含十年以上有期徒刑、无期徒刑，故风险等级为high。",
}


# ==========================================================================
def t_citations_unit():
    hr("1. citations 模块单元行为")
    from app.graph import citations as cit

    check("条号识别：中文/阿拉伯/带变体",
          cit.extract_cited_numbers("第二百零五条之一、第234条、第99条") == {205, 234, 99},
          str(cit.extract_cited_numbers("第二百零五条之一、第234条、第99条")))

    check("合法基线：int / 字符串 / 仅 ref 三种写法都能解析",
          cit.known_article_numbers([
              {"article_no": 205}, {"article_no": "234"}, {"article_ref": "第二百六十六条"},
          ]) == {205, 234, 266},
          str(cit.known_article_numbers([
              {"article_no": 205}, {"article_no": "234"}, {"article_ref": "第二百六十六条"}])))

    known = {205, 234}
    txt, removed = cit.sanitize_text("参见第二百零五条与第201条。", known)
    check("清洗：非法条号被剔除", removed == [201] and "第201条" not in txt, f"{txt} / {removed}")
    check("清洗：合法条号原样保留", "第二百零五条" in txt, txt)
    check("清洗：占位符不含『第X条』结构（保证幂等）",
          not cit.extract_cited_numbers(cit.CITATION_REMOVED))

    once, _ = cit.sanitize_text("第201条", known)
    twice, _ = cit.sanitize_text(once, known)
    check("清洗幂等：二次清洗不再变化", once == twice, f"{once} vs {twice}")

    check("空基线时不清洗（防灾难性误删）",
          cit.sanitize_text("第201条", set())[0] == "第201条")

    obj = {"article_id": "art_201", "article_no": 201, "point": "第201条",
           "subs": [{"deep": "第201条"}]}
    new, r = cit.sanitize_value(obj, known)
    check("递归：主键字段不被清洗", new["article_id"] == "art_201" and new["article_no"] == 201,
          str(new))
    check("递归：嵌套结构也被清洗", "第201条" not in json.dumps(new, ensure_ascii=False), str(new))
    check("递归：返回新对象，入参不被就地改写",
          obj["point"] == "第201条" and obj["subs"][0]["deep"] == "第201条")

    check("变体只拼一次",
          cit.canonical_ref({"article_ref": "第二百零五条", "variant": "之一"}) == "第二百零五条之一"
          and cit.canonical_ref({"article_ref": "第二百零五条之一", "variant": "之一"}) == "第二百零五条之一",
          cit.canonical_ref({"article_ref": "第二百零五条之一", "variant": "之一"}))

    weird = {"a": None, "b": 3, "c": True, "d": {"e": [1, "第201条", None]}}
    n2, _ = cit.sanitize_value(weird, known)
    check("异常类型不崩溃", n2["a"] is None and n2["b"] == 3 and n2["c"] is True)


# ==========================================================================
def _run_analyze(articles: List[Dict[str, Any]], payload: Dict[str, Any],
                 state_extra: Dict[str, Any] = None) -> Dict[str, Any]:
    """用打桩的 LLM 真实跑一遍 analyze_node，返回节点 patch。"""
    from app.graph import llm as llm_mod
    from app.graph.agents.analyze import analyze_node

    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(payload), {"prompt_tokens": 0})
    try:
        state: Dict[str, Any] = {"user_query": "测试", "retrieved_articles": articles}
        state.update(state_extra or {})
        return analyze_node(state)
    finally:
        llm_mod.chat_json = original


def t_analyze_integration():
    hr("2. analyze 节点出口清洗（用户反馈场景复现）")
    from app.graph import citations as cit
    from app.graph.agents.validate import _flatten_analysis, _program_check, _score

    patch = _run_analyze(ARTICLES, POISONED)
    ana = patch["analysis"]

    blob = json.dumps(ana, ensure_ascii=False)
    check("非法条号 201 已从全部字段消失", "201" not in _flatten_analysis(ana), blob[:200])
    check("合法条号 205 未被误删", "第二百零五条" in blob)

    c0, c1 = ana["candidate_charges"][0], ana["candidate_charges"][1]
    check("id 合法 → article_ref 以事实域重写", c0["article_ref"] == "第二百零五条", str(c0))
    check("id 伪造 → 绑定清空 + 结论降级",
          c1["article_id"] == "" and c1["article_ref"] == cit.REF_MISSING
          and c1["conclusion"] == "依现有信息无法认定", str(c1))
    check("legal_basis 的 ref 同样被重写",
          ana["legal_basis"][0]["article_ref"] == "第二百零五条", str(ana["legal_basis"]))
    check("系统标注只写一次（回环不会叠加）",
          c1["reasoning"].count("系统标注：原引用") == 1, c1["reasoning"])

    warns = " ".join(patch.get("warnings") or [])
    check("剔除动作留痕可审计", "已就地剔除" in warns, warns)

    issues = _program_check({"analysis": ana, "retrieved_articles": ARTICLES})
    score, passed = _score(issues)
    checks = [i["check"] for i in issues]
    check("闸门 A 不再报 C1 编造", "C1" not in checks, str(checks))
    check("绝对化表述仍能被 C5 抓到（清洗未误伤语义校验）",
          "C5" in checks or "肯定构成" not in blob, str(checks))
    print(f"   —— 修复后闸门 A：score={score} passed={passed} issues={checks}")


def t_robustness():
    hr("3. 健壮性边界（不得抛异常、不得误删）")
    from app.graph import citations as cit

    # a) 事实域完全没有条号基线 → 跳过清洗，内容原样保留
    no_no = [{"article_id": "art_x", "text": "某条文"}]
    p = _run_analyze(no_no, {"candidate_charges": [], "legal_basis": [],
                             "sentencing_reference": "参见第二百零五条",
                             "risk_level": "medium", "risk_reason": "r"})
    check("无条号基线时跳过清洗并告警",
          "第二百零五条" in str(p.get("analysis"))
          and any("跳过正文条号清洗" in w for w in (p.get("warnings") or [])),
          str(p.get("warnings")))

    # b) 事实域为空 → 维持原有降级行为
    p2 = _run_analyze([], POISONED)
    check("空事实域仍走降级（不研判）", p2.get("degraded") is True, str(p2)[:120])

    # c) 模型返回残缺 / 脏结构 → 节点不崩
    messy: Dict[str, Any] = {
        "candidate_charges": ["不是字典", None, {"charge": "x"}],
        "legal_basis": [None, "字符串", {"article_id": "art_205", "article_ref": "第201条"}],
        "sentencing_reference": None, "compliance_advice": [None, 5],
        "uncertainties": None, "risk_level": "high", "risk_reason": None,
        "extra_unknown_field": {"nested": ["第201条"]},
    }
    p3 = _run_analyze(ARTICLES, messy)
    check("脏结构不触发节点降级", not p3.get("degraded"), str(p3.get("errors")))
    check("脏结构里非法条号同样被清洗",
          "201" not in json.dumps(p3.get("analysis"), ensure_ascii=False),
          str(p3.get("analysis"))[:200])

    # d) 超深嵌套不爆栈
    deep: Any = "第201条"
    for _ in range(200):
        deep = {"k": [deep]}
    _, _r = cit.sanitize_value(deep, {205})
    check("超深嵌套有护栏，不抛异常", True)

    # e) 判例条目不污染法条条号基线
    mixed = ARTICLES + [{"doc_type": "判例", "case_id": "c1", "fact": "虚开增值税专用发票"}]
    check("判例不影响合法条号基线", cit.known_article_numbers(mixed) == {205, 234},
          str(cit.known_article_numbers(mixed)))


def t_validate_compat():
    hr("4. validate 侧口径一致性与既有行为保持")
    from app.graph import citations as cit
    from app.graph.agents.validate import _program_check

    st = {"analysis": {"legal_basis": [{"article_id": "art_205", "article_ref": "第二百零五条",
                                        "point": "p"}],
                       "candidate_charges": [], "risk_reason": "参见第999条"},
          "retrieved_articles": ARTICLES}
    issues = _program_check(st)
    c1 = [i for i in issues if i["check"] == "C1"]
    check("C1 仍能抓出正文里的非法条号", len(c1) == 1 and "999" in str(c1[0]["problem"]),
          str([i["problem"] for i in issues]))
    check("C1 与 analyze 用同一份基线",
          cit.extract_cited_numbers("第205条") <= cit.known_article_numbers(ARTICLES))


def main():
    t_citations_unit()
    t_analyze_integration()
    t_robustness()
    t_validate_compat()
    hr("结果")
    print(f"   PASS {PASS} / FAIL {FAIL}")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
