# -*- coding: utf-8 -*-
"""
阶段5 · 核心业务场景落地 · 快速单元测试（无模型加载）

覆盖：
  1. 场景解析 resolve_scenario（显式 > 意图 > 关键词；开关关闭回退）
  2. 研判提示词映射 get_analyze_system（咨询/研判/通用）
  3. 文书类型规范化 normalize_doc_type + 模板选择 get_document_prompt（含 snippet 溯源要求）
  4. 咨询/研判专属提示词关键约束存在性
  5. 溯源引用增强 tools.build_traceable_citations（条号 + 原文片段 + 去重）
  6. finalize 场景化免责声明注入（咨询额外提示；研判仅通用声明；开关关闭仅通用）

运行：python tests/smoke_scenarios.py
"""
from __future__ import annotations

import sys
import os

# 在导入业务模块前确保不触达真实 LLM
os.environ.setdefault("LLM_MOCK", "1")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from app.graph import scenarios
from app.graph import tools
from app.graph.prompts import (ANALYSIS_SYSTEM, CONSULT_SYSTEM, ASSESS_SYSTEM,
                                DRAFT_SYSTEM)
from app.graph.agents.finalize import finalize_node
from app.graph.state import new_state

_PASS = 0
_FAIL = 0
_FAILS = []


def _check(name: str, cond: bool, detail: str = ""):
    global _PASS, _FAIL
    if cond:
        _PASS += 1
    else:
        _FAIL += 1
        _FAILS.append(f"  ✗ {name} :: {detail}")


# ==========================================================================
# 1. 场景解析
# ==========================================================================
def test_resolve_scenario():
    # 显式指定优先
    _check("explicit-consultation",
           scenarios.resolve_scenario("consultation", "analysis", None, "随便") == "consultation")
    _check("explicit-risk",
           scenarios.resolve_scenario("risk_assessment", "analysis", None, "随便") == "risk_assessment")
    # drafting → document
    _check("drafting→document",
           scenarios.resolve_scenario(None, "drafting", "legal_opinion", "写意见书") == "document")
    # analysis + 风险关键词 → risk_assessment
    _check("analysis+risk-keyword→risk",
           scenarios.resolve_scenario(None, "analysis", None, "请做刑事合规风险研判") == "risk_assessment")
    # analysis + 无关键词 → consultation
    _check("analysis+no-keyword→consult",
           scenarios.resolve_scenario(None, "analysis", None, "盗窃怎么处罚") == "consultation")
    # retrieval → None
    _check("retrieval→None",
           scenarios.resolve_scenario(None, "retrieval", None, "第234条内容") is None)
    # 开关关闭：analysis 回退通用（None）
    old = config.ENABLE_SCENARIO_ROUTING
    config.ENABLE_SCENARIO_ROUTING = False
    _check("routing-off→None",
           scenarios.resolve_scenario(None, "analysis", None, "请做刑事合规风险研判") is None)
    config.ENABLE_SCENARIO_ROUTING = old


# ==========================================================================
# 2. 研判提示词映射
# ==========================================================================
def test_analyze_system_mapping():
    _check("consult→CONSULT_SYSTEM",
           scenarios.get_analyze_system("consultation") is CONSULT_SYSTEM)
    _check("risk→ASSESS_SYSTEM",
           scenarios.get_analyze_system("risk_assessment") is ASSESS_SYSTEM)
    _check("none→ANALYSIS_SYSTEM",
           scenarios.get_analyze_system(None) is ANALYSIS_SYSTEM)
    _check("document→ANALYSIS_SYSTEM",
           scenarios.get_analyze_system("document") is ANALYSIS_SYSTEM)


# ==========================================================================
# 3. 文书类型规范化 + 模板选择
# ==========================================================================
def test_doc_type_and_template():
    _check("norm-辩护词", scenarios.normalize_doc_type("辩护词") == "defense_points")
    _check("norm-法律意见书", scenarios.normalize_doc_type("法律意见书") == "legal_opinion")
    _check("norm-合规整改方案", scenarios.normalize_doc_type("合规整改方案") == "compliance_plan")
    _check("norm-key", scenarios.normalize_doc_type("defense_points") == "defense_points")
    _check("norm-unknown-raw", scenarios.normalize_doc_type("保密承诺书") == "保密承诺书")

    for key in ("defense_points", "legal_opinion", "compliance_plan"):
        p = scenarios.get_document_prompt(key)
        _check(f"prompt-{key}-非空且基于DRAFT", isinstance(p, str) and DRAFT_SYSTEM in p)
        _check(f"prompt-{key}-含snippet要求", "snippet" in p)
        _check(f"prompt-{key}-含模板结构", scenarios.DOC_TEMPLATES[key]["structure"] in p)


# ==========================================================================
# 4. 咨询 / 研判专属提示词关键约束
# ==========================================================================
def test_prompt_constraints():
    _check("CONSULT-不替代律师",
           "不替代专业律师意见" in CONSULT_SYSTEM)
    _check("CONSULT-封闭事实域",
           "参考法条" in CONSULT_SYSTEM and "禁止" in CONSULT_SYSTEM)
    _check("CONSULT-输出结构一致",
           "candidate_charges" in CONSULT_SYSTEM and "risk_level" in CONSULT_SYSTEM)
    _check("ASSESS-三级风险",
           "high" in ASSESS_SYSTEM and "medium" in ASSESS_SYSTEM and "low" in ASSESS_SYSTEM)
    _check("ASSESS-整改建议",
           "整改建议" in ASSESS_SYSTEM)


# ==========================================================================
# 5. 溯源引用增强
# ==========================================================================
def test_traceable_citations():
    articles = [
        {"article_id": "art_234", "article_ref": "第二百三十四条",
         "text": "故意伤害他人身体的，处三年以下有期徒刑、拘役或者管制。",
         "hierarchy_path": "分则 / 侵犯公民人身权利、民主权利罪 / / 第二百三十四条"},
        {"article_id": "art_235", "article_ref": "第二百三十五条",
         "text": "过失伤害他人致人重伤的，处三年以下有期徒刑或者拘役。",
         "hierarchy_path": "分则 / 侵犯公民人身权利、民主权利罪 / / 第二百三十五条"},
    ]
    cites = [
        {"article_id": "art_234", "article_ref": "第二百三十四条", "point": "定性依据"},
        {"article_id": "art_234", "article_ref": "第二百三十四条", "point": "重复应被去重"},
        {"article_id": "art_999", "article_ref": "第九百九十九条", "point": "不在召回集"},  # 应丢弃
    ]
    out = tools.build_traceable_citations(cites, articles)
    _check("traceable-去重", len(out) == 1, f"期望1条，实际{len(out)}")
    c = out[0]
    _check("traceable-条号", c["article_ref"] == "第二百三十四条")
    _check("traceable-原文片段", c["snippet"].startswith("故意伤害他人身体的"), c.get("snippet"))
    _check("traceable-层级路径", "分则" in c["hierarchy_path"])


# ==========================================================================
# 6. finalize 场景化免责声明注入
# ==========================================================================
def _mini_state(scenario, intent="analysis", with_analysis=True):
    st = new_state("盗窃怎么处罚", scenario=scenario)
    st["intent"] = intent
    st["retrieved_articles"] = [
        {"article_id": "art_264", "article_ref": "第二百六十四条",
         "text": "盗窃公私财物，数额较大的，或者多次盗窃、入户盗窃、携带凶器盗窃、扒窃的，"
                 "处三年以下有期徒刑、拘役或者管制，并处或者单处罚金。",
         "hierarchy_path": "分则 / 侵犯财产罪 / / 第二百六十四条"},
    ]
    if with_analysis:
        st["analysis"] = {
            "fact_summary": "事实",
            "candidate_charges": [{"charge": "盗窃", "article_id": "art_264",
                                   "article_ref": "第二百六十四条", "conclusion": "可能构成",
                                   "reasoning": "x",
                                   "elements": {"主体": "满足", "主观方面": "满足",
                                                "客体": "满足", "客观方面": "满足"}}],
            "legal_basis": [{"article_id": "art_264", "article_ref": "第二百六十四条",
                             "point": "定性依据"}],
            "risk_level": "low", "risk_reason": "r",
        }
    return st


def test_finalize_disclaimer():
    # 咨询场景：通用声明 + 专项「不替代律师意见」都出现
    s1 = _mini_state("consultation")
    p1 = finalize_node(s1)
    ans1 = p1["final_answer"]
    _check("consult-含通用声明", config.LEGAL_DISCLAIMER in ans1)
    _check("consult-含专项提示", config.CONSULT_DISCLAIMER in ans1)
    _check("consult-溯源引用带片段",
           any(c.get("snippet", "").startswith("盗窃公私财物") for c in p1["citations"]),
           str(p1["citations"]))
    _check("consult-记录场景", p1.get("scenario") == "consultation")

    # 研判场景：仅通用声明，不应出现咨询专项提示
    s2 = _mini_state("risk_assessment")
    p2 = finalize_node(s2)
    ans2 = p2["final_answer"]
    _check("risk-含通用声明", config.LEGAL_DISCLAIMER in ans2)
    _check("risk-不含咨询专项", config.CONSULT_DISCLAIMER not in ans2)


if __name__ == "__main__":
    test_resolve_scenario()
    test_analyze_system_mapping()
    test_doc_type_and_template()
    test_prompt_constraints()
    test_traceable_citations()
    test_finalize_disclaimer()

    print(f"\n阶段5 场景测试：{_PASS} 通过 / {_FAIL} 失败")
    if _FAILS:
        print("\n".join(_FAILS))
        raise SystemExit(1)
    print("全部通过 ✅")
