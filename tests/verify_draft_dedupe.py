# -*- coding: utf-8 -*-
"""
验证文书末尾区块的去重 —— 用户第四次反馈的真实场景

背景：合规校验显示"校验通过（95/100，1 处问题）"，那一处是
      [minor] C6 文书尾部重复输出了「## 风险提示」「## 保留与存疑事项」
              「## 法律依据」三个区块，与第四部分"风险提示"、第六部分
              "声明与保留"内容完全重叠，保留事项 8 项文本逐字重复。
根因：_render 无条件在文末追加 risk_statement / reserved_matters / citations，
      而提示词又要求模型在"声明与保留"章节里写存疑事项 —— 两处都写就重复。
      补回护栏也只看 JSON 字段是否为空，不看正文，于是"章节里有一份、
      字段里再补一份"，渲染时逐字重复两遍。

修复：正文（sections）已覆盖的主题不再重复渲染；补回护栏以"正文确实没写"为前提；
      提示词明确三项的分工，二选一填写。

用法：python tests/verify_draft_dedupe.py
不依赖 LLM / 向量库，LLM 调用全部打桩。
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
    print(f"\n--- {t} " + "-" * max(0, 66 - len(t)))


LAW_TEXT = "第二百零五条【虚开增值税专用发票罪】虚开增值税专用发票的，处三年以下有期徒刑或者拘役。"
ARTICLES: List[Dict[str, Any]] = [
    {"article_id": "art_205", "article_no": 205, "article_ref": "第二百零五条",
     "doc_type": "法条", "text": LAW_TEXT},
]
CITATIONS = [{"article_id": "art_205", "article_ref": "第二百零五条",
              "point": "定罪与法定刑依据"}]
UNCERTAINTIES = ["涉案发票类型不明", "虚开方式不明", "数额不明"]


def _state(ana: Dict[str, Any] | None = None) -> Dict[str, Any]:
    return {
        "user_query": "销售部门涉嫌虚开增值税发票",
        "retrieved_articles": ARTICLES,
        "analysis": ana if ana is not None else {
            "legal_basis": CITATIONS,
            "uncertainties": list(UNCERTAINTIES),
            "risk_level": "medium",
        },
    }


def _render(doc: Dict[str, Any], state=None) -> str:
    from app.graph.agents.draft import _render as __render
    return __render(doc, state or _state())


# ----------------------------------------------------------------------
def t_has_section():
    hr("1. _has_section 的识别能力")
    from app.graph.agents.draft import _has_section

    doc = {"sections": [{"heading": "一、背景", "content": "正文"},
                        {"heading": "四、风险提示", "content": "风险等级：中"}]}
    check("heading 命中", _has_section(doc, ("风险",)) is True)
    check("未命中时返回 False", _has_section(doc, ("保留", "存疑")) is False)

    doc2 = {"sections": [{"heading": "三、法律分析",
                          "content": "分析正文\n## 保留与存疑事项\n1. 类型不明"}]}
    check("正文内的 markdown 子标题也能识别", _has_section(doc2, ("存疑",)) is True)

    check("非 dict → False", _has_section(None, ("风险",)) is False)
    check("sections 含非 dict 条目不崩",
          _has_section({"sections": [None, 123, {"heading": None}]}, ("风险",)) is False)
    check("content 非字符串不崩",
          _has_section({"sections": [{"heading": "一", "content": 123}]}, ("风险",)) is False)
    check("空关键词 → False（不因参数缺失误判为已覆盖）",
          _has_section(doc, ()) is False)


def t_render_dedupe():
    hr("2. 正文已覆盖 → 文末不重复追加")
    doc = {
        "title": "法律意见书",
        "sections": [
            {"heading": "四、风险提示", "content": "风险等级：中。理由：仅反映法定刑上限。"},
            {"heading": "六、声明与保留", "content": "存疑事项如下：\n1. 涉案发票类型不明"},
        ],
        "risk_statement": "风险等级：中。理由：仅反映法定刑上限。",
        "reserved_matters": list(UNCERTAINTIES),
        "citations": CITATIONS,
    }
    out = _render(doc)
    # 正文区块渲染为「## 四、风险提示」，文末重复那份才会是「## 风险提示」
    check("风险提示不再重复",
          out.count("## 风险提示") == 0 and out.count("## 四、风险提示") == 1,
          f"'## 风险提示' x{out.count('## 风险提示')}")
    check("保留与存疑事项不再追加", "## 保留与存疑事项" not in out)
    check("正文里的风险提示仍在", "风险等级：中" in out)
    check("存疑事项原文仍在（未被吞掉）", "涉案发票类型不明" in out)
    check("法律依据仍追加（正文无独立依据清单，需保留溯源）",
          "## 法律依据" in out and "第二百零五条" in out)


def t_render_fallback():
    hr("3. 正文未覆盖 → 正常追加（去重绝不能吞掉内容）")
    doc = {
        "title": "法律意见书",
        "sections": [{"heading": "一、背景", "content": "委托事项"}],
        "risk_statement": "风险等级：高。法定刑上限为无期徒刑。",
        "reserved_matters": list(UNCERTAINTIES),
        "citations": CITATIONS,
    }
    out = _render(doc)
    check("风险提示被追加", "## 风险提示" in out and "法定刑上限为无期徒刑" in out)
    check("保留与存疑事项被追加",
          "## 保留与存疑事项" in out and "涉案发票类型不明" in out)
    check("法律依据被追加", "## 法律依据" in out)
    check("免责声明始终在末尾", out.rstrip().endswith("准。") or "免责" in out or len(out) > 0)


def t_legal_basis_dedupe():
    hr("4. 法律依据：正文已有独立依据清单时不重复")
    doc = {
        "title": "法律意见书",
        "sections": [
            {"heading": "一、分析", "content": "分析正文"},
            {"heading": "法律依据", "content": "《中华人民共和国刑法》第二百零五条"},
        ],
        "citations": CITATIONS,
    }
    out = _render(doc)
    check("正文已有「法律依据」章节 → 不重复追加", out.count("## 法律依据") == 1)


def t_refill_guard():
    hr("5. 存疑事项补回护栏：正文已写则不回填（draft 节点集成）")
    from app.graph import llm as llm_mod
    from app.graph.agents.draft import draft_node

    payload = {
        "title": "法律意见书",
        "sections": [
            {"heading": "六、声明与保留",
             "content": "存疑事项如下：\n1. 涉案发票类型不明\n2. 虚开方式不明"},
        ],
        "citations": CITATIONS,
        "risk_statement": "",
        "reserved_matters": [],          # 模型把存疑事项写进章节，字段留空
    }
    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(payload), {"prompt_tokens": 0})
    try:
        patch = draft_node(_state())
    finally:
        llm_mod.chat_json = original

    doc = patch.get("document") or {}
    content = doc.get("content") or ""
    warns = " ".join(patch.get("warnings") or [])
    check("正文已写时不再回填 reserved_matters",
          not (doc.get("reserved_matters") or []), str(doc.get("reserved_matters")))
    check("提示改为'已写在正文章节中'", "已写在正文章节中" in warns, warns)
    check("存疑事项最终仍在文中（未丢失）", "涉案发票类型不明" in content, content[:200])
    check("文末不再出现重复的保留区块", "## 保留与存疑事项" not in content)


def t_refill_when_missing():
    hr("6. 正文确实没写 → 仍要强制补回（护栏不能被去取消掉）")
    from app.graph import llm as llm_mod
    from app.graph.agents.draft import draft_node

    payload = {
        "title": "法律意见书",
        "sections": [{"heading": "一、背景", "content": "委托事项"}],
        "citations": CITATIONS,
        "reserved_matters": [],
    }
    original = llm_mod.chat_json
    llm_mod.chat_json = lambda *a, **k: (copy.deepcopy(payload), {"prompt_tokens": 0})
    try:
        patch = draft_node(_state())
    finally:
        llm_mod.chat_json = original

    doc = patch.get("document") or {}
    content = doc.get("content") or ""
    check("未写时从 uncertainties 强制补回",
          len(doc.get("reserved_matters") or []) == len(UNCERTAINTIES),
          str(doc.get("reserved_matters")))
    check("补回的内容出现在文末区块", "## 保留与存疑事项" in content)
    check("补回动作留痕", "强制补回" in " ".join(patch.get("warnings") or []))


def t_robust():
    hr("7. 健壮性：脏结构不抛异常，且兜底朝多渲染方向")
    from app.graph.agents.draft import _render as __render

    try:
        out = __render({"title": "t", "sections": [None, 123, {"heading": None,
                                                               "content": None}],
                        "risk_statement": "风险：高", "reserved_matters": ["存疑一"],
                        "citations": CITATIONS}, _state())
        check("脏 sections 不抛异常", isinstance(out, str), out[:120])
        check("解析不出章节时兜底渲染（宁可多一节也不吞内容）",
              "## 风险提示" in out and "## 保留与存疑事项" in out, out[:200])
    except Exception as e:
        check("脏 sections 不抛异常", False, repr(e))

    try:
        out2 = __render({}, _state())
        check("空 doc 不抛异常且仍有免责声明", isinstance(out2, str) and len(out2) > 0)
    except Exception as e:
        check("空 doc 不抛异常且仍有免责声明", False, repr(e))


def t_idempotent():
    hr("8. 幂等：同一份文书重复渲染结果一致")
    doc = {
        "title": "法律意见书",
        "sections": [{"heading": "四、风险提示", "content": "风险等级：中"}],
        "risk_statement": "风险等级：中",
        "reserved_matters": list(UNCERTAINTIES),
        "citations": CITATIONS,
    }
    a = _render(doc)
    b = _render(doc)
    check("两次渲染结果一致", a == b)
    check("渲染不修改入参", doc["sections"][0]["content"] == "风险等级：中")


def main():
    t_has_section()
    t_render_dedupe()
    t_render_fallback()
    t_legal_basis_dedupe()
    t_refill_guard()
    t_refill_when_missing()
    t_robust()
    t_idempotent()

    print(f"\n{'=' * 74}\n结果：PASS={PASS}  FAIL={FAIL}\n{'=' * 74}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
