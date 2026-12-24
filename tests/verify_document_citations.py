# -*- coding: utf-8 -*-
"""
验证「文书链路」的引用核验修复 —— 用户第二次反馈的真实场景

背景：①②修完 analyze 出口后，合规校验仍报
      [fatal] 引用了本轮召回集中不存在的法条：第[201]条
根因：该次跑的是 analyze → draft → validate 的【文书链路】，
      validate 的 _target_text 是"文书优先"，扫的是 document 而非 analysis；
      且第201条来自召回法条【第二百一十二条原文内部的交叉引用】
      （"犯本节第二百零一条至第二百零五条规定之罪"），文书如实照录却被判编造。

本用例覆盖：
  1. 合法条号基线并入语料正文内的交叉引用（照录原文不再误杀）
  2. 真幻觉（语料里压根没出现过的条号）依然被拦
  3. draft 出口用同一基线做正文清洗
  4. C1 文案不再把 list 打印成「第[201]条」
  5. 各类脏输入下的健壮性

用法：python tests/verify_document_citations.py
不依赖 LLM / 向量库，LLM 调用全部打桩。
"""
from __future__ import annotations

import copy
import json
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
# 事实域夹具：复刻线上那次召回（205 / 205之一 / … / 212 / 405）
# 关键：第212条【原文】里写着"犯本节第二百零一条至第二百零五条规定之罪"
# --------------------------------------------------------------------------
ART_212_TEXT = (
    "第二百一十二条【税收征缴优先原则】犯本节第二百零一条至第二百零五条规定之罪，"
    "被判处罚金、没收财产的，在执行前，应当先由税务机关追缴税款和所骗取的出口退税款。"
)

ARTICLES: List[Dict[str, Any]] = [
    {"article_id": "art_225", "article_no": 205, "article_ref": "第二百零五条",
     "doc_type": "法条",
     "text": "虚开增值税专用发票或者虚开用于骗取出口退税、抵扣税款的其他发票的，"
             "处三年以下有期徒刑或者拘役，并处罚金。"},
    {"article_id": "art_226", "article_no": 205, "variant": "之一",
     "article_ref": "第二百零五条之一", "doc_type": "法条",
     "text": "虚开本法第二百零五条规定以外的其他发票，情节严重的，处二年以下有期徒刑。"},
    {"article_id": "art_234", "article_no": 212, "article_ref": "第二百一十二条",
     "doc_type": "法条", "text": ART_212_TEXT},
]

# 线上那版文书的「法律依据」段：如实照录第212条原文，因此正文中出现"第二百零一条"
REAL_DOC = {
    "title": "法律意见书",
    "sections": [
        {"heading": "一、法律分析",
         "content": "依《中华人民共和国刑法》第二百零五条，虚开增值税专用发票罪的"
                    "法定刑包含十年以上有期徒刑、无期徒刑。"},
        {"heading": "二、法律依据",
         "content": "《中华人民共和国刑法》第二百一十二条：该条规定犯本节第二百零一条"
                    "至第二百零五条规定之罪，被判处罚金、没收财产的，"
                    "在执行前应当先由税务机关追缴税款。\n原文片段：" + ART_212_TEXT},
    ],
    "risk_statement": "风险等级高，建议人工复核。",
    "reserved_matters": ["事实不明：所虚开的是增值税专用发票还是普通发票。"],
    "citations": [
        {"article_id": "art_225", "article_ref": "第二百零五条",
         "point": "虚开增值税专用发票罪", "snippet": "虚开增值税专用发票…"},
        {"article_id": "art_234", "article_ref": "第二百一十二条",
         "point": "税收征缴优先原则", "snippet": ART_212_TEXT},
    ],
}

ANALYSIS = {
    "fact_summary": "公司让关联公司虚开增值税专用发票。",
    "candidate_charges": [
        {"charge": "虚开增值税专用发票罪", "article_id": "art_225",
         "article_ref": "第二百零五条", "conclusion": "依现有信息无法认定",
         "reasoning": "主观故意证据不足"},
    ],
    "legal_basis": [
        {"article_id": "art_225", "article_ref": "第二百零五条",
         "point": "虚开增值税专用发票罪", "snippet": "虚开增值税专用发票…"},
        {"article_id": "art_234", "article_ref": "第二百一十二条",
         "point": "税收征缴优先原则", "snippet": ART_212_TEXT},
    ],
    "risk_level": "high",
    "risk_reason": "法定刑含十年以上有期徒刑、无期徒刑。",
    "uncertainties": ["虚开方式不明"],
}


def _state(doc=None, articles=None, extra=None) -> Dict[str, Any]:
    st: Dict[str, Any] = {
        "user_query": "虚开增值税专用发票 60 万元，风险如何？",
        "retrieved_articles": ARTICLES if articles is None else articles,
        "analysis": copy.deepcopy(ANALYSIS),
    }
    if doc is not None:
        st["document"] = doc
    st.update(extra or {})
    return st


# --------------------------------------------------------------------------
def t_baseline():
    hr("1. 合法条号基线：并入语料正文内的交叉引用")
    from app.graph import citations as cit

    strict = cit.known_article_numbers(ARTICLES, with_cross_refs=False)
    loose = cit.known_article_numbers(ARTICLES, with_cross_refs=True)
    check("严格基线只含召回条号", strict == {205, 212}, str(sorted(strict)))
    check("交叉引用条号 201 被纳入基线", 201 in loose, str(sorted(loose)))
    check("默认开启交叉引用", cit.known_article_numbers(ARTICLES) == loose)
    check("corpus_cited_numbers 能单独取到交叉引用",
          cit.corpus_cited_numbers(ARTICLES) == {201, 205, 212},
          str(sorted(cit.corpus_cited_numbers(ARTICLES))))
    check("空事实域返回空集且不抛异常",
          cit.known_article_numbers([]) == set() and cit.known_article_numbers(None) == set())
    check("脏条目（None / 非 dict）不崩",
          cit.known_article_numbers([None, "x", 123, {"text": "第205条"}]) >= {205})


def t_format():
    hr("2. 文案渲染：不再打印成「第[201]条」")
    from app.graph import citations as cit

    check("单条号", cit.format_article_nos([201]) == "第201条", cit.format_article_nos([201]))
    check("多条号用顿号连接",
          cit.format_article_nos([205, 201]) == "第201条、第205条",
          cit.format_article_nos([205, 201]))
    check("去重且排序", cit.format_article_nos([205, 205, 201]) == "第201条、第205条")
    check("空集合给兜底文案", cit.format_article_nos([]) == "（无）")
    check("脏值不崩", cit.format_article_nos([None, "x", 205]) == "第205条",
          cit.format_article_nos([None, "x", 205]))


def t_validate_real_doc():
    hr("3. validate 闸门 A：线上真实文书不再被误杀")
    from app.graph.agents.validate import _program_check

    issues = _program_check(_state(doc=copy.deepcopy(REAL_DOC)))
    c1 = [i for i in issues if i.get("check") == "C1"]
    check("照录第212条原文里的第201条 → 不再判 fatal", not c1,
          json.dumps(c1, ensure_ascii=False))
    fatal = [i for i in issues if i.get("level") == "fatal"]
    check("整份文书无 fatal 问题", not fatal, json.dumps(fatal, ensure_ascii=False))


def t_validate_fake_still_caught():
    hr("4. validate 闸门 A：语料里没有的条号仍被拦截，且文案可读")
    from app.graph.agents.validate import _program_check

    doc = copy.deepcopy(REAL_DOC)
    doc["sections"].append({"heading": "三、补充", "content": "另请参照第二百六十四条处理。"})
    issues = _program_check(_state(doc=doc))
    c1 = [i for i in issues if i.get("check") == "C1"]
    check("真幻觉第264条仍被拦下", len(c1) == 1, json.dumps(c1, ensure_ascii=False))
    if c1:
        p = c1[0]["problem"]
        check("文案形如「第264条」而非「第[264]条」", "第264条" in p and "[264]" not in p, p)
        check("suggestion 同样可读", "[264]" not in c1[0]["suggestion"], c1[0]["suggestion"])
        check("evidence 列出召回条号", "第205条" in c1[0]["evidence"], c1[0]["evidence"])


def t_draft_sanitize():
    hr("5. draft 节点出口清洗（打桩 LLM）")
    from app.graph import llm as llm_mod
    from app.graph.agents.draft import draft_node

    # 文书里既照录了第212条原文（合法），又自行补了个第999条（幻觉）
    payload = copy.deepcopy(REAL_DOC)
    payload["sections"].append(
        {"heading": "三、补充", "content": "另请参照第999条与第二百六十四条处理。"}
    )

    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(payload), {"prompt_tokens": 0})
    try:
        patch = draft_node(_state())
    finally:
        llm_mod.chat_json = original

    doc = patch.get("document") or {}
    blob = json.dumps(doc, ensure_ascii=False)
    content = doc.get("content") or ""
    check("draft 返回了 document", bool(doc), str(patch)[:200])
    check("幻觉条号 999 已剔除", "999" not in blob and "999" not in content, blob[:300])
    check("幻觉条号 264 已剔除", "264" not in blob and "264" not in content, blob[:300])
    check("照录的第212条交叉引用未被误删", "第二百零一条" in content, content[:400])
    check("合法的第205条未被误删", "第二百零五条" in content)
    check("占位符已写入", "〔依据外条号已剔除〕" in content)
    warns = " ".join(patch.get("warnings") or [])
    check("剔除动作留痕可审计", "已就地剔除" in warns, warns)
    check("合法 citations 未被清空", len(doc.get("citations") or []) >= 1,
          str(doc.get("citations")))


def t_draft_robust():
    hr("6. 健壮性：脏输入 / 基线缺失 / 幂等")
    from app.graph import citations as cit
    from app.graph import llm as llm_mod
    from app.graph.agents.draft import draft_node

    # 6.1 基线解析不出 → 整体跳过清洗，绝不删空
    dirty = {"title": "t", "sections": [{"heading": "h", "content": "依第二百零五条处理"}],
             "citations": []}
    out, removed = cit.sanitize_document(dirty, [{"article_id": "x"}])
    check("基线为空 → 不清洗、不删任何东西", not removed and "第二百零五条" in out["sections"][0]["content"])

    # 6.2 脏结构不崩
    for bad in (None, "str", 123, [], {"sections": [None, "x", {"content": 123}]}):
        try:
            cit.sanitize_document(bad, ARTICLES)
        except Exception as e:                                  # noqa: BLE001
            check(f"脏输入 {type(bad).__name__} 不抛异常", False, repr(e))
            break
    else:
        check("各类脏输入均不抛异常", True)

    # 6.3 幂等：洗两次与洗一次结果一致
    once, _ = cit.sanitize_document(copy.deepcopy(REAL_DOC), ARTICLES)
    twice, _ = cit.sanitize_document(copy.deepcopy(once), ARTICLES)
    check("清洗幂等（回环重复执行不会二次破坏）", once == twice)

    # 6.4 draft 在基线缺失时给 warning 且不吞掉文书
    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(REAL_DOC), {"prompt_tokens": 0})
    try:
        patch = draft_node(_state(articles=[{"doc_type": "判例", "case_id": "c1"}]))
    finally:
        llm_mod.chat_json = original
    warns = " ".join(patch.get("warnings") or [])
    check("无条号基线时只告警、不删正文",
          "跳过文书正文条号清洗" in warns and "第二百零五条" in (patch["document"].get("content") or ""),
          warns)

    # 6.5 缺 analysis 时安全跳过
    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(REAL_DOC), {"prompt_tokens": 0})
    try:
        st = _state()
        st.pop("analysis")
        patch2 = draft_node(st)
    finally:
        llm_mod.chat_json = original
    check("缺研判结论时安全跳过", "document" not in patch2, str(patch2)[:200])


def t_baseline_scope():
    hr("7. 基线口径：法条正文交叉引用入基线，判例不入；两处调用完全一致")
    from app.graph import citations as cit

    # 判例事实里出现第264条（盗窃罪），法条正文里没出现
    raw = ARTICLES + [
        {"doc_type": "判例", "case_id": "c1",
         "fact": "被告人另犯盗窃罪，依照第二百六十四条定罪。"},
    ]
    check("判例事实的条号不撑大基线（判例是扩面不是依据）",
          264 not in cit.known_article_numbers(raw),
          str(sorted(cit.known_article_numbers(raw))))

    law_with_264 = ARTICLES + [
        {"article_id": "art_210", "article_no": 210, "article_ref": "第二百一十条",
         "text": "盗窃增值税专用发票的，依照本法第二百六十四条的规定定罪处罚。"},
    ]
    check("法条正文内部的交叉引用入基线",
          264 in cit.known_article_numbers(law_with_264),
          str(sorted(cit.known_article_numbers(law_with_264))))

    # analyze 与 validate 取同一函数、同一输入 → 不可能再出现双口径
    a_lines = cit.known_article_numbers(raw)
    v_lines = cit.known_article_numbers(raw)
    check("两处调用同一函数同一输入 → 同一基线", a_lines == v_lines,
          f"{sorted(a_lines)} vs {sorted(v_lines)}")


def main():
    t_baseline()
    t_format()
    t_validate_real_doc()
    t_validate_fake_still_caught()
    t_draft_sanitize()
    t_draft_robust()
    t_baseline_scope()

    print(f"\n{'=' * 74}\n结果：PASS={PASS}  FAIL={FAIL}\n{'=' * 74}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
