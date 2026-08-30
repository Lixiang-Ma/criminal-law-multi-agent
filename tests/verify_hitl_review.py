# -*- coding: utf-8 -*-
"""
HITL 复核闭环验证：修改（revise）回流 + 退回（reject）替换 + approve 横幅。

覆盖：
  1) 路由纯函数 after_human_review / after_finalize 在各场景下的分支；
  2) human_review._apply_decision 的修改计数与封顶；
  3) finalize 在 reject 时以「不予出具」说明替换正文、revise 横幅准确；
  4) 提示词把 human_feedback 注入重生成；
  5) 真实图 interrupt→resume：revise 回流重生成并再次中断；approve 收口带横幅；
     reject 收口为退回说明；revise 达上限后停止自动重生成。
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

os.environ.setdefault("LLM_MOCK", "1")
import config

config.CHECKPOINT_TYPE = "memory"          # 用内存 checkpointer，避免触碰 sqlite
config.GRAPH_ENABLE_CHECKPOINT = True
config.HITL_ENABLED = True
config.HITL_REVIEW_ON_HIGH_RISK = True

from app.graph.state import new_state
import app.graph.builder as builder
import app.graph.agents.analyze as analyze_mod
import app.graph.agents.draft as draft_mod
import app.graph.agents.validate as validate_mod
import app.graph.agents.retrieve as retrieve_mod
import app.graph.agents.adversarial as adversarial_mod
from app.graph import routers
from app.graph.agents.human_review import _apply_decision
from app.graph.agents.finalize import finalize_node, _finalize_reject
from app.graph.prompts import build_analysis_user, build_draft_user
from app.graph.runner import run, resume

# ---------------- 用桩节点替换真实 LLM 链路 ----------------
_ARTICLES = [{"doc_type": "法条", "article_id": "art1", "article_ref": "第X条",
              "point": "测试依据", "text": "条文内容", "hierarchy_path": "总则"}]


def _fake(state, config=None):
    return {}


def fake_retrieve(state, config=None):
    return {"retrieved_articles": _ARTICLES, "retrieval_confidence": 0.9,
            "rewritten_query": state.get("user_query", "")}


def fake_adversarial(state, config=None):
    return {"adversarial_summary": {"consensus": ["共识A"], "divergences": ["分歧B"],
                                    "focus_for_analysis": ["重点C"]},
            "adversarial_rounds": 1, "adversarial_divergence": 0.3,
            "adversarial_transcript": []}


def fake_analyze(state, config=None):
    return {
        "analysis": {
            "candidate_charges": [{"charge": "测试罪", "article_ref": "第X条",
                                    "conclusion": "构成"}],
            "legal_basis": [{"article_id": "art1", "article_ref": "第X条", "point": "测试依据"}],
            "risk_level": "high", "fact_summary": "案情", "uncertainties": [],
            "compliance_advice": [], "sentencing_reference": "",
        },
        "risk_level": "high",
        "need_human_review": True,        # 强制触发 HITL 中断
        "warnings": [],
    }


def fake_draft(state, config=None):
    return {"document": {"title": "法律意见书", "sections": [{"heading": "一、事实",
                  "content": "事实内容"}], "citations": [], "content": "# 法律意见书\n\n## 一、事实\n事实内容"}}


def fake_validate(state, config=None):
    return {"validation_report": {"score": 100, "issues": []}, "validation_passed": True}


def fake_validation_gate(state, config=None):
    return {"route_decision": "finalize"}


builder.retrieve_node = fake_retrieve
builder.adversarial_node = fake_adversarial
builder.analyze_node = fake_analyze
builder.draft_node = fake_draft
builder.validate_node = fake_validate
routers.validation_gate = fake_validation_gate
analyze_mod.analyze_node = fake_analyze
draft_mod.draft_node = fake_draft
validate_mod.validate_node = fake_validate
retrieve_mod.retrieve_node = fake_retrieve
adversarial_mod.adversarial_node = fake_adversarial

import langgraph.graph
builder.get_graph(force_rebuild=True)     # 用桩节点重新编译


# ---------------- 断言工具 ----------------
PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
    print(("  ✅ " if cond else "  ❌ ") + name)


# ============ 1) 路由纯函数 ============
print("\n[1] 路由 after_human_review / after_finalize")
base = {"revise_count": 0, "revision_active": False}
check("直通(无 action) → END", routers.after_human_review({**base, "human_review_action": None}) == "END")
check("revise 未达标 → analyze", routers.after_human_review({**base, "human_review_action": "revise", "revise_count": 1}) == "analyze")
check("revise 达上限(>3) → finalize", routers.after_human_review({**base, "human_review_action": "revise", "revise_count": 4}) == "finalize")
check("approve → finalize", routers.after_human_review({**base, "human_review_action": "approve"}) == "finalize")
check("reject → finalize", routers.after_human_review({**base, "human_review_action": "reject"}) == "finalize")
check("初次产出(action=None) → human_review", routers.after_finalize({**base, "human_review_action": None}) == "human_review")
check("修改回环中 → human_review", routers.after_finalize({**base, "revision_active": True}) == "human_review")
check("已决议 → END", routers.after_finalize({**base, "human_review_action": "approve", "revision_active": False}) == "END")


# ============ 2) 决策计数与封顶 ============
print("\n[2] _apply_decision 修改计数")
st0 = new_state("q", hitl_allowed=True)
d1 = _apply_decision({"action": "revise", "comment": "补充自首情节"}, st0)
check("revise_count=1", d1.get("revise_count") == 1)
check("revision_active=True", d1.get("revision_active") is True)
check("need_human_review=True(revise)", d1.get("need_human_review") is True)
st2 = {**st0, "revise_count": 3}
d2 = _apply_decision({"action": "revise"}, st2)
check("第4次 revise 封顶 revision_active=False", d2.get("revision_active") is False)
check("第4次 revise 不再回流(达上限)", d2.get("revise_count") == 4)
da = _apply_decision({"action": "approve"}, st0)
check("approve need_human_review=False", da.get("need_human_review") is False)
check("approve revision_active=False", da.get("revision_active") is False)
dr = _apply_decision({"action": "reject"}, st0)
check("reject need_human_review=False", dr.get("need_human_review") is False)


# ============ 3) finalize 渲染 ============
print("\n[3] finalize reject 替换 / revise 横幅")
reject_state = new_state("q", hitl_allowed=True)
reject_state["human_review_action"] = "reject"
reject_state["human_feedback"] = "[复核退回] 事实不清"
out_r = finalize_node(reject_state)
check("reject 以退回说明替换正文", "不予出具" in (out_r.get("final_answer") or ""))
check("reject 不含原报告正文(事实内容)", "事实内容" not in (out_r.get("final_answer") or ""))
check("reject 附复核意见", "事实不清" in (out_r.get("final_answer") or ""))
check("reject citations 清空", out_r.get("citations") == [])

rev_state = new_state("q", hitl_allowed=True)
rev_state["human_review_action"] = "revise"
rev_state["revision_active"] = True
rev_state["analysis"] = {"candidate_charges": [], "legal_basis": [], "risk_level": "low"}
out_rev = finalize_node(rev_state)
check("revise回环中横幅提示再次复核", "再次复核" in (out_rev.get("final_answer") or ""))

app_state = new_state("q", hitl_allowed=True)
app_state["human_review_action"] = "approve"
app_state["analysis"] = {"candidate_charges": [], "legal_basis": [], "risk_level": "low"}
out_app = finalize_node(app_state)
check("approve 横幅已通过", "已通过执业律师人工复核" in (out_app.get("final_answer") or ""))


# ============ 4) 提示词注入 ============
print("\n[4] 提示词注入 human_feedback")
pa = build_analysis_user({**new_state("q"), "human_feedback": "[复核要求修改] 请补充量刑情节"})
check("analysis 提示词含复核意见", "执业律师复核修改意见" in pa and "补充量刑情节" in pa)
pd = build_draft_user({**new_state("q"), "human_feedback": "[复核要求修改] 调整立场",
                       "analysis": {"candidate_charges": []}})
check("draft 提示词含复核意见", "执业律师复核修改意见" in pd and "调整立场" in pd)
check("无 feedback 时不注入", "执业律师复核修改意见" not in build_analysis_user(new_state("q")))


# ============ 5) 真实图 interrupt → resume ============
print("\n[5] 真实图 interrupt→resume（revise 回流 / approve / reject / 封顶）")

def fresh_thread():
    return "hitl_test_" + os.urandom(4).hex()

# 5a. revise 一次 → 应再次中断（说明回流重生成成功）
sid = fresh_thread()
out = run("请研判某行为是否构成犯罪", hitl_allowed=True)
# run 同步接口在中断时返回的 out 带 interrupt 字段
check("首次运行触发中断", out.get("status") == "interrupted")
out2 = resume(sid if False else out.get("session_id"), {"action": "revise", "comment": "补充自首情节"})
check("revise 后再次中断(回流重生成)", out2.get("status") == "interrupted")
check("revise 计数已累计(>=1)", (out2.get("revise_count") or 0) >= 1)

# 5b. 在二次中断上 approve → 收口且带横幅
sid2 = out2.get("session_id")
out3 = resume(sid2, {"action": "approve"})
check("approve 后收口 completed", out3.get("status") == "completed")
check("approve 最终答案含复核横幅", "已通过执业律师人工复核" in (out3.get("final_answer") or ""))

# 5c. 新会话直接 reject → 收口为退回说明，原报告不出现
sid3 = fresh_thread()
o3 = run("请研判某行为", hitl_allowed=True)
o4 = resume(o3.get("session_id"), {"action": "reject", "comment": "事实不清打回"})
check("reject 收口 completed", o4.get("status") == "completed")
check("reject 最终答案为退回说明", "不予出具" in (o4.get("final_answer") or ""))
check("reject 最终答案无原报告正文", "事实内容" not in (o4.get("final_answer") or ""))

# 5d. 连续 revise 4 次 → 第4次达上限不再自动重生成（仍收口，带上限提示）
sid4 = fresh_thread()
cur = run("请研判某行为", hitl_allowed=True)
s = cur.get("session_id")
for i in range(4):
    cur = resume(s, {"action": "revise", "comment": f"第{i+1}次修改"})
    s = cur.get("session_id")
    if cur.get("status") == "completed":
        break
check("revise 达上限后停止自动重生成(收口)", cur.get("status") == "completed")
check("revise 计数封顶=4", (cur.get("revise_count") or 0) == 4)
check("达上限最终答案带上限提示", "达到上限" in (cur.get("final_answer") or "") or "不再自动重生成" in (cur.get("final_answer") or ""))


print(f"\n==== 结果：{PASS} 通过 / {FAIL} 失败 ====")
sys.exit(1 if FAIL else 0)
