# -*- coding: utf-8 -*-
"""
验证 D 方案：风险等级的【门控值】与【展示值】解耦

背景：提示词把 high 定义为"法定刑含十年以上、无期"——条文的静态属性。
同一个 risk_level 却同时被拿去做两件事：
  · 门控：high → need_human_review → interrupt()（要的是"是否触及重罪"）
  · 展示：报告头部 🔴高 / 🟠中 / 🟢低（要的是"本案暴露程度"）
于是出现"结论：依现有信息无法认定"却顶着 🔴高 的自相矛盾。

D 方案：门控继续用模型原始判定 risk_declared（保持高敏感度，触及重罪一律转人工），
展示改用按结论确信度封顶后的 risk_level。两个诉求各自满足。

用法：python tests/verify_risk_decoupling.py
不依赖 LLM / 向量库，LLM 调用打桩。
"""
from __future__ import annotations

import copy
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


ARTICLES: List[Dict[str, Any]] = [
    {"article_id": "art_205", "article_no": 205, "article_ref": "第二百零五条",
     "doc_type": "法条",
     "text": "虚开增值税专用发票的，处三年以下有期徒刑或者拘役，并处罚金；"
             "虚开的税款数额巨大或者有其他特别严重情节的，处十年以上有期徒刑或者无期徒刑。"},
]

LEGAL_BASIS = [{"article_id": "art_205", "article_ref": "第二百零五条",
                "point": "虚开增值税专用发票罪", "snippet": "虚开增值税专用发票的…"}]


def _charge(conclusion: str) -> Dict[str, Any]:
    return {"charge": "虚开增值税专用发票罪", "article_id": "art_205",
            "article_ref": "第二百零五条", "conclusion": conclusion,
            "reasoning": "主观故意证据不足"}


def _payload(conclusions: List[str], risk: str = "high", basis=None) -> Dict[str, Any]:
    return {
        "fact_summary": "公司让关联公司虚开增值税专用发票，税额 60 万元。",
        "candidate_charges": [_charge(c) for c in conclusions],
        "legal_basis": LEGAL_BASIS if basis is None else basis,
        "risk_level": risk,
        "risk_reason": "法定刑含十年以上有期徒刑、无期徒刑。",
    }


def _run_analyze(payload: Dict[str, Any]) -> Dict[str, Any]:
    from app.graph import llm as llm_mod
    from app.graph.agents.analyze import analyze_node

    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(payload), {"prompt_tokens": 0})
    try:
        return analyze_node({"user_query": "测试", "retrieved_articles": ARTICLES})
    finally:
        llm_mod.chat_json = original


# --------------------------------------------------------------------------
def t_reconcile_unit():
    hr("1. _reconcile_risk 单元：只降不升")
    from app.graph.agents.analyze import _reconcile_risk

    d = lambda cons, basis=LEGAL_BASIS: _reconcile_risk(
        {"candidate_charges": [_charge(c) for c in cons], "legal_basis": basis}, "high")

    check("全部无法认定 → 封顶 medium", d(["依现有信息无法认定"]) == ("medium", "全部候选罪名结论为「依现有信息无法认定」"),
          str(d(["依现有信息无法认定"])))
    check("全部不构成 → 封顶 low", d(["不构成"])[0] == "low", str(d(["不构成"])))
    check("可能构成 → 不封顶", d(["可能构成"]) == ("high", ""), str(d(["可能构成"])))
    check("混合结论 → 不封顶（有罪名可能构成）",
          d(["依现有信息无法认定", "可能构成"]) == ("high", ""),
          str(d(["依现有信息无法认定", "可能构成"])))
    check("无有效法条依据 → 封顶 medium", d(["可能构成"], [])[0] == "medium", str(d(["可能构成"], [])))

    # 【只降不升】绝不能把 medium 抬成 high —— 抬升等于替模型做入罪判断
    for dec in ("low", "medium"):
        got = _reconcile_risk({"candidate_charges": [_charge("可能构成")],
                               "legal_basis": LEGAL_BASIS}, dec)
        check(f"declared={dec} 时不会被抬升", got == (dec, ""), str(got))

    # 无候选罪名时不应误判为"全部不构成"
    got = _reconcile_risk({"candidate_charges": [], "legal_basis": LEGAL_BASIS}, "high")
    check("候选罪名为空 → 不封顶（信息不足，不猜）", got == ("high", ""), str(got))


def t_robust():
    hr("2. 健壮性：脏输入不崩、不误判")
    from app.graph.agents.analyze import _reconcile_risk

    cases = [
        ("candidate_charges 含非 dict", {"candidate_charges": [None, "x", 123], "legal_basis": LEGAL_BASIS}),
        ("conclusion 缺失", {"candidate_charges": [{"charge": "a"}], "legal_basis": LEGAL_BASIS}),
        ("conclusion 为 None", {"candidate_charges": [{"conclusion": None}], "legal_basis": LEGAL_BASIS}),
        ("整份 analysis 为 None", None),
        ("legal_basis 为 None", {"candidate_charges": [], "legal_basis": None}),
    ]
    for name, bad in cases:
        try:
            got = _reconcile_risk(bad, "high")
            check(f"{name} → 不抛异常", True, str(got))
        except Exception as e:                                   # noqa: BLE001
            check(f"{name} → 不抛异常", False, repr(e))

    got = _reconcile_risk({"candidate_charges": [None, "x"], "legal_basis": LEGAL_BASIS}, "high")
    check("脏条目被过滤后按'无有效结论'处理 → 不封顶", got == ("high", ""), str(got))


def t_analyze_decoupling():
    hr("3. analyze：展示值与门控值解耦（四种结论）")
    for name, cons, want_display in [
        ("全部无法认定", ["依现有信息无法认定"], "medium"),
        ("可能构成", ["可能构成"], "high"),
        ("全部不构成", ["不构成"], "low"),
        ("混合", ["依现有信息无法认定", "可能构成"], "high"),
    ]:
        p = _run_analyze(_payload(cons))
        ana = p["analysis"]
        check(f"{name} → 展示 {want_display}", p["risk_level"] == want_display, str(p["risk_level"]))
        check(f"{name} → 原始判定保留为 high", ana.get("risk_declared") == "high",
              str(ana.get("risk_declared")))
        check(f"{name} → 触及重罪仍转人工", p["need_human_review"] is True)

    p = _run_analyze(_payload(["可能构成"], basis=[]))
    check("无有效法条依据 → 展示封顶 medium", p["risk_level"] == "medium", str(p["risk_level"]))
    check("无有效法条依据 → 仍转人工", p["need_human_review"] is True)

    # 模型给 medium 的场景：不应被抬升，也不该因 medium 触发门控
    p = _run_analyze(_payload(["可能构成"], risk="medium"))
    check("declared=medium → 展示仍为 medium", p["risk_level"] == "medium")
    check("declared=medium → 不触发 high 门控", p["need_human_review"] is False)

    # 非法取值归一
    p = _run_analyze(_payload(["可能构成"], risk="非常高"))
    check("非法等级归一为 medium", p["risk_level"] == "medium", str(p["risk_level"]))
    check("归一动作留痕", any("取值非法" in w for w in (p.get("warnings") or [])),
          str(p.get("warnings")))


def t_idempotent():
    hr("4. 回环幂等：重复执行不会把展示值二次压低")
    from app.graph.agents.analyze import _reconcile_risk

    data = {"candidate_charges": [_charge("依现有信息无法认定")], "legal_basis": LEGAL_BASIS}
    once, _ = _reconcile_risk(data, "high")
    twice, _ = _reconcile_risk({**data, "risk_level": once}, once)
    check("二次封顶结果不变", once == twice == "medium", f"{once} / {twice}")


def t_review_reasons():
    hr("5. human_review 复核理由：看门控值，且与展示值不矛盾")
    from app.graph.agents.human_review import _review_reasons

    # 5.1 解耦场景：展示 medium、原始 high → 仍要给出"为什么停"
    st = {"analysis": {"risk_level": "medium", "risk_declared": "high",
                       "risk_reason": "法定刑上限为无期徒刑"},
          "risk_level": "medium", "need_human_review": True}
    reasons = _review_reasons(st)
    check("人被叫停时看得到理由", len(reasons) == 1, str(reasons))
    check("理由文案不再写「风险等级为高」（与 🟠中 矛盾）",
          reasons and "风险等级为「高」" not in reasons[0], str(reasons))
    check("理由写明触及重罪", reasons and "触及重罪" in reasons[0], str(reasons))

    # 5.2 兼容：analysis 里没有 risk_declared（旧 state / 测试直接构造）
    st2 = {"analysis": {"risk_level": "high", "risk_reason": "r"}, "risk_level": "high"}
    check("缺 risk_declared 时回退到 state.risk_level",
          len(_review_reasons(st2)) == 1, str(_review_reasons(st2)))
    # 5.3 无重罪信号时不得凭空编一条重罪理由（兜底理由由函数自身保证，不在本用例范围）
    st3 = {"risk_level": "medium"}
    check("展示 medium 且无 declared → 不给重罪理由",
          not any("触及重罪" in r for r in _review_reasons(st3)), str(_review_reasons(st3)))


def main():
    t_reconcile_unit()
    t_robust()
    t_analyze_decoupling()
    t_idempotent()
    t_review_reasons()

    print(f"\n{'=' * 74}\n结果：PASS={PASS}  FAIL={FAIL}\n{'=' * 74}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
