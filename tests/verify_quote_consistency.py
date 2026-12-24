# -*- coding: utf-8 -*-
"""
验证 C2 引文一致性的判定修复 —— 用户第三次反馈的真实场景

背景：合规校验报
      [fatal] 直接引述的条文内容与召回原文不一致
根因：C2 把【任何 ≥12 字的引号内容】一律当作"对法条原文的直接引述"，
      要求它与召回语料逐字一致。而线上触发它的那段是模型自己的概括：
        "上述类案均以「发票种类为增值税专用发票、存在抵扣行为、虚开税款数额可查」为事实前提"
      ——引号在这里用于强调/标注，不是引述条文。整串比对必然不中，于是 fatal。
      附带缺陷：语料用 `text or fact or judgment_snippet` 短路取值，
      判例的裁判主文永远进不了语料，如实照录判例主文也会被误杀。

修复后的判定：先用 n-gram 重合度判断这段【是不是在引述】，再分级。
      exact 逐字照录 → 通过；altered 形似但有改动 → fatal；
      partial 部分形似 → major；fabricated 自称条文却无对应 → major；
      free 模型自述/术语强调 → 不报（宁可漏检，不可误杀）。

用法：python tests/verify_quote_consistency.py
不依赖 LLM / 向量库。
"""
from __future__ import annotations

import sys
import time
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
    print(f"\n--- {t} " + "-" * max(0, 66 - len(t)))


# ----------------------------------------------------------------------
# 语料：真实法条 205 + 一条判例（fact 与 judgment_snippet 同时存在）
# ----------------------------------------------------------------------
LAW_TEXT = (
    "第二百零五条【虚开增值税专用发票、用于骗取出口退税、抵扣税款发票罪】"
    "虚开增值税专用发票或者虚开用于骗取出口退税、抵扣税款的其他发票的，"
    "处三年以下有期徒刑或者拘役，并处二万元以上二十万元以下罚金；"
    "虚开的税款数额较大或者有其他严重情节的，处三年以上十年以下有期徒刑；"
    "虚开的税款数额巨大或者有其他特别严重情节的，处十年以上有期徒刑或者无期徒刑。"
)
PRECEDENT = {
    "doc_type": "判例",
    "case_id": "ca7221d6",
    "fact": "被告单位在无实际经营业务的情况下让他人为自己虚开增值税专用发票三十六张，"
            "并抵扣税款人民币430995.7元。",
    "judgment_snippet": "一、被告单位某某公司犯虚开增值税专用发票罪，判处罚金人民币二十万元；"
                        "二、被告人华某犯虚开增值税专用发票罪，判处有期徒刑三年，缓刑三年六个月。",
}
ARTICLES: List[Dict[str, Any]] = [
    {"article_id": "art_205", "article_no": 205, "article_ref": "第二百零五条",
     "doc_type": "法条", "text": LAW_TEXT},
    dict(PRECEDENT),
]

# 逐字照录的原文片段（≥12 字，取自 LAW_TEXT）
EXACT_QUOTE = "虚开增值税专用发票或者虚开用于骗取出口退税、抵扣税款的其他发票的"


def _doc(content: str) -> Dict[str, Any]:
    return {"title": "法律意见书", "sections": [{"heading": "一", "content": content}],
            "content": content}


def _c2(issues: List[Dict[str, Any]]):
    return [i for i in issues if i.get("check") == "C2"]


def _run(content: str, articles=None) -> List[Dict[str, Any]]:
    from app.graph.agents.validate import _program_check
    st = {"retrieved_articles": ARTICLES if articles is None else articles,
          "document": _doc(content)}
    return _program_check(st)


# ----------------------------------------------------------------------
def t_classify():
    hr("1. classify_quote 的分级判定")
    from app.graph import citations as cit
    corpus = cit.corpus_text(ARTICLES)

    k, r = cit.classify_quote(EXACT_QUOTE, corpus)
    check("逐字照录 → exact", k == "exact" and r == 1.0, f"{k} {r}")

    k, r = cit.classify_quote(
        EXACT_QUOTE + "，处五年以下有期徒刑或者拘役", corpus)
    check("照录但改刑期 → 落入待报类别（非 free / 非 exact）",
          k not in ("free", "exact") and r >= cit.RATIO_PARTIAL, f"{k} {r:.3f}")

    k, r = cit.classify_quote(
        "虚开增值税专用发票或者虚开用于骗取出口退税、抵扣税款的其他发票的，"
        "处三年以下有期徒刑或者拘役，并处五万元以上五十万元以下罚金", corpus)
    check("照录但改罚金数额 → 落入待报类别",
          k not in ("free", "exact") and r >= cit.RATIO_PARTIAL, f"{k} {r:.3f}")

    k, r = cit.classify_quote(
        "发票种类为增值税专用发票、存在抵扣行为、虚开税款数额可查", corpus)
    check("线上误杀的那段自述 → free（不报）", k == "free", f"{k} {r:.3f}")

    k, r = cit.classify_quote("销售部门虚开增值税专用发票", corpus)
    check("术语强调（13 字）→ free", k == "free", f"{k} {r:.3f}")

    k, r = cit.classify_quote("所虚开发票种类不同则罪名不同", corpus)
    check("分歧点标注 → free", k == "free", f"{k} {r:.3f}")

    k, r = cit.classify_quote(
        "虚开增值税专用发票的，处七年以下有期徒刑，并处一百万元以下罚金", corpus)
    check("自称条文（含法定刑措辞）却与语料无对应 → fabricated", k == "fabricated",
          f"{k} {r:.3f}")


def t_ratio_bounds():
    hr("2. quote_overlap_ratio 的边界与健壮性")
    from app.graph import citations as cit
    corpus = cit.corpus_text(ARTICLES)

    check("空串 → 0.0", cit.quote_overlap_ratio("", corpus) == 0.0)
    check("非字符串 → 0.0", cit.quote_overlap_ratio(None, corpus) == 0.0)
    check("语料为空 → 0.0", cit.quote_overlap_ratio(EXACT_QUOTE, "") == 0.0)
    check("短于 n 且命中 → 1.0", cit.quote_overlap_ratio("虚开增值税专用发票", corpus) == 1.0)
    check("短于 n 且未命中 → 0.0", cit.quote_overlap_ratio("完全不相干的词", corpus) == 0.0)
    check("重合度落在 [0,1]", 0.0 <= cit.quote_overlap_ratio(
        EXACT_QUOTE + "补充一句模型自己的话", corpus) <= 1.0)
    check("去除空白后比对（法条正文含排版空格）",
          cit.classify_quote(EXACT_QUOTE, "  ".join(LAW_TEXT))[0] == "exact")


def t_corpus():
    hr("3. 语料构造：拼接而非 or 短路")
    from app.graph import citations as cit

    txt = cit.corpus_text(ARTICLES)
    check("判例 fact 在语料中", "三十六张" in txt)
    check("判例裁判主文在语料中（旧写法会漏掉 judgment_snippet）",
          "缓刑三年六个月" in txt, txt[:80])
    check("法条正文在语料中", EXACT_QUOTE in txt)

    only_law = cit.corpus_text(ARTICLES, include_precedent=False)
    check("include_precedent=False 时排除判例", "缓刑三年六个月" not in only_law)

    dirty: List[Any] = [None, 123, "字符串条目", {"text": None}, {"fact": 456},
                        {"judgment_snippet": "有效文本"}]
    check("脏条目不抛异常且有效文本仍被取到",
          "有效文本" in cit.corpus_text(dirty))
    check("空语料 → 空串", cit.corpus_text([]) == "" and cit.corpus_text(None) == "")


def t_validate_no_false_positive():
    hr("4. 闸门 A：不再误杀模型自述（线上真实场景回放）")
    doc = (
        "## 三、类案参考\n"
        "参照类案〔ca7221d6〕的裁判要旨，该案中被告单位在无实际经营业务的情况下"
        "让他人为自己虚开增值税专用发票三十六张并抵扣税款人民币430995.7元。"
        "上述类案均以“发票种类为增值税专用发票、存在抵扣行为、虚开税款数额可查”"
        "为事实前提，而本案上述前提事实均尚不明确，故类案仅可作为后续查明事实后"
        "评估法律后果的参考，不能据以认定本案已构成犯罪。\n"
        "另需关注“销售部门虚开增值税专用发票”与“所虚开发票种类不同则罪名不同”两个分歧点。\n"
        "原文片段：第二百零五条【虚开增值税专用发票、用于骗取出口退税、抵扣税款发票罪】"
        f"{LAW_TEXT[len('第二百零五条【虚开增值税专用发票、用于骗取出口退税、抵扣税款发票罪】'):]}"
    )
    issues = _run(doc)
    check("线上报错的那份文书 → 不再产生 C2", _c2(issues) == [],
          str([(i["check"], i["level"], i["problem"]) for i in issues]))
    check("同一份文书 C1（条号真实性）也不误报",
          [i for i in issues if i.get("check") == "C1"] == [], str(issues))


def t_validate_still_catches():
    hr("5. 真引述失真依然被拦（不能为了不误杀而放过）")
    bad = f"原文片段：第二百零五条“{EXACT_QUOTE}，处五年以下有期徒刑或者拘役，并处二万元以上二十万元以下罚金”"
    iss = _c2(_run(bad))
    check("改刑期 → C2 fatal", len(iss) == 1 and iss[0]["level"] == "fatal", str(iss))

    bad2 = f"原文片段：第二百零五条“{EXACT_QUOTE}，处三年以下有期徒刑或者拘役，并处五万元以上五十万元以下罚金”"
    iss2 = _c2(_run(bad2))
    check("改罚金数额 → C2 fatal", len(iss2) == 1 and iss2[0]["level"] == "fatal", str(iss2))

    made = "该行为“处七年以下有期徒刑，并处一百万元以下罚金”，情节特别严重的从重处罚。"
    iss3 = _c2(_run(made))
    check("编造法定刑 → C2 major（不是放过，也不是 fatal 一击致命）",
          len(iss3) == 1 and iss3[0]["level"] == "major", str(iss3))

    check("evidence 带重合度百分比，便于人工定位",
          (iss3 or [{}])[0].get("evidence", "").find("%") > 0,
          str(iss3))


def test_partial_and_precedent():
    hr("6. 省略式引用与判例主文照录")
    from app.graph import citations as cit
    corpus = cit.corpus_text(ARTICLES)

    k, r = cit.classify_quote(
        "虚开增值税专用发票或者虚开用于骗取出口退税……处三年以下有期徒刑或者拘役", corpus)
    check("省略式引用 → ellipsis（major 提示核对，不按改动原文论处）",
          k == "ellipsis", f"{k} {r:.3f}")

    doc_ell = "法条原文：“虚开增值税专用发票或者虚开用于骗取出口退税……处三年以下有期徒刑或者拘役”"
    iss_e = _c2(_run(doc_ell))
    check("省略式引用 → major 而非 fatal",
          len(iss_e) == 1 and iss_e[0]["level"] == "major", str(iss_e))

    iss = _c2(_run("裁判主文：“一、被告单位某某公司犯虚开增值税专用发票罪，"
                   "判处罚金人民币二十万元；二、被告人华某犯虚开增值税专用发票罪，"
                   "判处有期徒刑三年，缓刑三年六个月。”"))
    check("如实照录判例裁判主文 → 不报（旧写法会误杀）", iss == [], str(iss))

    iss2 = _c2(_run(f"法条原文：“{EXACT_QUOTE}”"))
    check("如实照录法条原文 → 不报", iss2 == [], str(iss2))


def test_severity_order():
    hr("7. 多处引号时报最严重的一处（而不是碰巧第一个）")
    doc = (f"其一“发票种类为增值税专用发票、存在抵扣行为、虚开税款数额可查”；"
           f"其二“{EXACT_QUOTE}，处五年以下有期徒刑或者拘役，并处二万元以上二十万元以下罚金”；"
           f"其三“销售部门虚开增值税专用发票”。")
    iss = _c2(_run(doc))
    check("只报一处", len(iss) == 1, str(iss))
    check("报的是 fatal 那处而非自述", iss and iss[0]["level"] == "fatal", str(iss))


def test_empty_corpus():
    hr("8. 无召回语料时的降级方向（朝安全侧，但不一击致命）")
    from app.graph.agents.validate import _program_check, _score
    st = {"retrieved_articles": [], "document": _doc(f"原文：“{EXACT_QUOTE}”")}
    iss = _c2(_program_check(st))
    check("空语料 → 记一条 C2 提示", len(iss) == 1, str(iss))
    check("级别为 minor（不是 fatal）", iss and iss[0]["level"] == "minor", str(iss))
    check("缺语料提示本身不构成阻断", _score(iss)[1] is True, str(_score(iss)))


def test_robust():
    hr("9. 健壮性：脏输入不抛异常")
    from app.graph.agents.validate import _program_check
    from app.graph import citations as cit

    dirty_arts: List[Any] = [None, 123, {"text": None}, {"fact": 4}, dict(PRECEDENT)]
    try:
        r = _program_check({"retrieved_articles": dirty_arts,
                            "document": _doc("测试“一段十二字以上的引用内容在这里”文本")})
        check("脏 articles 不抛异常", isinstance(r, list), str(r))
    except Exception as e:
        check("脏 articles 不抛异常", False, repr(e))

    try:
        r2 = _program_check({"retrieved_articles": ARTICLES, "document": None,
                             "analysis": None})
        check("document / analysis 均为空不崩溃", isinstance(r2, list), str(r2))
    except Exception as e:
        check("document / analysis 均为空不崩溃", False, repr(e))

    try:
        r3 = _program_check({"retrieved_articles": ARTICLES,
                             "document": {"content": 12345}})
        check("content 非字符串不崩溃", isinstance(r3, list), str(r3))
    except Exception as e:
        check("content 非字符串不崩溃", False, repr(e))

    check("classify_quote 入参为 None → free 不报错",
          cit.classify_quote(None, cit.corpus_text(ARTICLES))[0] == "free")


def test_perf():
    hr("10. 性能：大语料下不拖慢校验")
    from app.graph import citations as cit
    big = [{"doc_type": "法条", "article_no": 200 + i,
            "text": (LAW_TEXT * 20)} for i in range(40)]      # 约 数万字
    t0 = time.time()
    corpus = cit.corpus_text(big)
    for _ in range(20):
        cit.classify_quote(EXACT_QUOTE + "，并处罚金若干", corpus)
    dt = time.time() - t0
    check("40 条长法条 × 20 次判定 < 3s", dt < 3.0, f"{dt:.2f}s")


def main():
    t_classify()
    t_ratio_bounds()
    t_corpus()
    t_validate_no_false_positive()
    t_validate_still_catches()
    test_partial_and_precedent()
    test_severity_order()
    test_empty_corpus()
    test_robust()
    test_perf()

    print(f"\n{'=' * 74}\n结果：PASS={PASS}  FAIL={FAIL}\n{'=' * 74}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
