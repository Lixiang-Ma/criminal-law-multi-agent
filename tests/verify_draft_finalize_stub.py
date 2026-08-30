# -*- coding: utf-8 -*-
"""
桩隔离验证：draft 内联引注 + finalize 对 drafting 闸门逻辑。

绕过沙箱 Chroma/langgraph 冷加载：
- prompts.build_draft_user 直接调用（仅依赖 config）。
- finalize.finalize_node 在导入前把 app.graph 的重度子模块
  (tools / scenarios / state / agents.base) 替换为桩，避免触发 chroma。
"""
import sys
import os
import types

# 把项目根加入 sys.path，确保能 import app 包
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# --------------------------------------------------------------------------
# 1) 桩：替换 finalize 依赖的重度子模块
# --------------------------------------------------------------------------
def _make_module(name, **attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


# app.graph.state —— GraphState 仅作类型注解，运行期不需要真实对象
state_mod = _make_module(
    "app.graph.state",
    GraphState=dict,
    total_latency_ms=lambda state: 0.0,
    make_error=lambda *a, **k: {},
    make_timing=lambda *a, **k: {},
)
sys.modules["app.graph.state"] = state_mod

# app.graph.tools
def _build_traceable_citations(raw_citations, retrieved_articles):
    out = []
    for c in (raw_citations or []):
        if isinstance(c, dict):
            out.append({
                "article_id": c.get("article_id"),
                "article_ref": c.get("article_ref"),
                "point": c.get("point"),
                "snippet": "",
            })
    return out


sys.modules["app.graph.tools"] = _make_module(
    "app.graph.tools", build_traceable_citations=_build_traceable_citations
)

# app.graph.scenarios
sys.modules["app.graph.scenarios"] = _make_module(
    "app.graph.scenarios",
    resolve_scenario=lambda *a, **k: None,
    scenario_disclaimer=lambda *a, **k: None,
)

# app.graph.agents.base —— node 退化为恒等装饰器
def _node(name, critical=False):
    def deco(fn):
        return fn
    return deco


sys.modules["app.graph.agents.base"] = _make_module(
    "app.graph.agents.base", node=_node, usage_patch=lambda *a, **k: {}
)
# 注意：不要替换 app.graph.agents 包本身，否则子模块 finalize 无法作为包成员导入。
# 仅桩 base 子模块即可（finalize 通过 `from app.graph.agents.base import ...` 取桩）。

# --------------------------------------------------------------------------
# 2) 导入被测模块
# --------------------------------------------------------------------------
from app.graph.prompts import build_draft_user, format_precedents_for_draft
import app.graph.agents.finalize as finalize_mod
from app.graph.agents.finalize import finalize_node

# --------------------------------------------------------------------------
# 3) 构造样例判例（fact 故意给超长，验证"不截断"）
# --------------------------------------------------------------------------
LONG_FACT = "被告人张三于某年某月实施行为，" + ("事实细节X" * 600)  # ~3600 字
SAMPLE_PRECEDENTS = [
    {
        "case_id": "case-001",
        "crime_type": ["合同诈骗罪"],
        "law_articles": [224],
        "fact": LONG_FACT,
        "judgment_snippet": "一、被告人张三犯合同诈骗罪，判处有期徒刑三年。",
        "sentence": ["有期徒刑三年"],
        "fine": ["罚金人民币五万元"],
    },
    {
        "case_id": "case-002",
        "crime_type": ["危险驾驶罪"],
        "law_articles": [133],
        "fact": "被告人李四醉酒后驾驶机动车被查获。",
        "judgment_snippet": "被告人李四犯危险驾驶罪，判处拘役二个月。",
        "sentence": ["拘役二个月"],
        "fine": ["罚金人民币四千元"],
    },
]


def _check(label, cond, detail=""):
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {label}" + (f" — {detail}" if detail else ""))
    return cond


# --------------------------------------------------------------------------
# 4) 验证 A：draft 内联引注（含"不截断"）
# --------------------------------------------------------------------------
print("=" * 60)
print("验证 A：draft 内联引注（build_draft_user 注入【类案参考】）")
print("=" * 60)

draft_state = {
    "doc_type": "法律意见书",
    "user_query": "请就本次合同诈骗事项出具法律意见书",
    "analysis": {"legal_basis": [{"article_id": "art_224", "article_ref": "第二百二十四条"}]},
    "retrieved_articles": [],
    "case_precedents": SAMPLE_PRECEDENTS,
}
draft_user = build_draft_user(draft_state)

a1 = _check("draft 提示词含【类案参考】区块", "【类案参考】" in draft_user)
a2 = _check("内联引注指明'正文内引注、不单列附录'",
            "正文内以引注方式融入" in draft_user)
# 关键：fact 全文不截断
fmt = format_precedents_for_draft(SAMPLE_PRECEDENTS)
a3 = _check("判例 fact 全文保留（未截断到 200/420 字）",
            LONG_FACT in fmt,
            detail=f"注入 fact 长度={len(LONG_FACT)}，render 中含完整 fact={'是' if LONG_FACT in fmt else '否'}")
a4 = _check("draft 提示词透传了 case_id/crime",
            "case-001" in draft_user and "合同诈骗罪" in draft_user)

# --------------------------------------------------------------------------
# 5) 验证 B：finalize 闸门（drafting 不追加独立"八"章节）
# --------------------------------------------------------------------------
print()
print("=" * 60)
print("验证 B：finalize 对 drafting 跳过独立『八、相关判例参考』")
print("=" * 60)

# 5.1 drafting 意图：document 已含正文，判例应内联，finalize 不再追加"八"
drafting_state = {
    "intent": "drafting",
    "document": {
        "content": "# 法律意见书\n## 一、事实概述\n...本案事实...\n## 三、法律分析\n参照类案 case-001 裁判要旨...",
        "citations": [{"article_id": "art_224", "article_ref": "第二百二十四条", "point": "合同诈骗"}],
    },
    "analysis": None,
    "case_precedents": SAMPLE_PRECEDENTS,
    "retrieved_articles": [],
}
drafting_out = finalize_node(drafting_state)
b1 = _check("drafting：final_answer 不含『八、相关判例参考』",
            "八、相关判例参考" not in drafting_out["final_answer"])

# 5.2 analysis 意图：判例应以附录形式保留（截断到 200 字）
analysis_state = {
    "intent": "analysis",
    "document": None,
    "analysis": {
        "fact_summary": "某行为事实",
        "legal_basis": [{"article_id": "art_224", "article_ref": "第二百二十四条", "point": "合同诈骗"}],
    },
    "case_precedents": SAMPLE_PRECEDENTS,
    "retrieved_articles": [],
}
analysis_out = finalize_node(analysis_state)
b2 = _check("analysis：final_answer 含『八、相关判例参考』附录",
            "八、相关判例参考" in analysis_out["final_answer"])
# 附录应截断长 fact（不超过 200 + 省略后缀）
appx = analysis_out["final_answer"]
b3 = _check("analysis 附录对长 fact 做了截断（不出现完整 3600 字 fact）",
            LONG_FACT not in appx,
            detail="附录 fact 已被截断到 200 字")

# 5.3 反向确认：drafting 正文里本就应有判例引注（验证"内联"闭环）
b4 = _check("drafting：正文内容保留了判例引注痕迹（case-001 已在正文）",
            "case-001" in drafting_out["final_answer"])

print()
all_pass = all([a1, a2, a3, a4, b1, b2, b3, b4])
print("=" * 60)
print("总判定:", "ALL PASS ✅" if all_pass else "HAS FAIL ❌")
print("=" * 60)
sys.exit(0 if all_pass else 1)
