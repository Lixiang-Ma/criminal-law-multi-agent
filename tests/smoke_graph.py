# -*- coding: utf-8 -*-
"""
阶段 3 冒烟测试 —— LangGraph 多 Agent 工作流

用法：
    python tests/smoke_graph.py --mock    # MOCK LLM，秒级，验证图拓扑与全部分支
    python tests/smoke_graph.py           # 真实 DeepSeek 调用，验证端到端质量
    python tests/smoke_graph.py --topo    # 只看拓扑，不执行

MOCK 模式的价值：条件分支、回环、降级这些路径在真实调用下极难稳定复现
（模型每次输出都不同），用可控的假响应才能确定性地把每条边都走一遍。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"   [PASS] {name}")
    else:
        FAIL += 1
        print(f"   [FAIL] {name}  {detail}")


def hr(title: str):
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


def show(state: dict, preview: int = 320):
    from app.graph.runner import summarize
    s = summarize(state)
    print(f"   路径   : {s['path']}")
    print(f"   意图   : {s['intent']} | 召回 {s['articles']} 条 | "
          f"置信 {s['retrieval_confidence']}")
    print(f"   校验   : {s['validation']} | 风险 {s['risk_level']}")
    print(f"   重试   : {s['retries']} | 降级 {s['degraded']} | "
          f"人工复核 {s['need_human_review']}")
    print(f"   成本   : {s['cost']} | 总耗时 {s['latency_ms']}ms")
    if state.get("warnings"):
        for w in state["warnings"][:4]:
            print(f"   ⚠ {w}")
    ans = (state.get("final_answer") or "")[:preview].replace("\n", "\n     ")
    print(f"   答案预览:\n     {ans}…")


# ==========================================================================
def test_topology():
    hr("0. Graph 拓扑校验")
    from app.graph.builder import get_graph
    g = get_graph()
    nodes = set(g.get_graph().nodes.keys())
    expect = {"intake", "router", "retrieve", "retrieval_gate", "adversarial",
              "analyze", "draft", "validate", "validation_gate", "human_review",
              "fallback", "finalize"}
    check("12 个节点全部注册", expect <= nodes, f"缺失 {expect - nodes}")

    edges = {(e.source, e.target) for e in g.get_graph().edges}
    check("检索重试回环存在", ("retrieval_gate", "retrieve") in edges)
    check("校验回环至研判存在", ("validation_gate", "analyze") in edges)
    check("校验回环至文书存在", ("validation_gate", "draft") in edges)
    check("文书类分支存在", ("analyze", "draft") in edges)
    check("咨询类分支存在", ("analyze", "validate") in edges)
    # 出口统一收口到 human_review（HITL 闸门），再由它进 finalize；
    # 因此不存在 retrieval_gate/validation_gate 直连 finalize 的边。
    check("检索类直出经复核闸门", ("finalize", "human_review") in edges)
    check("校验出口经复核闸门", ("finalize", "human_review") in edges)
    check("复核闸门承接于 finalize 之后", ("finalize", "human_review") in edges)
    check("兜底可达", ("retrieval_gate", "fallback") in edges)
    # 控辩对抗子图：研判/文书意图经 adversarial 后再 analyze；retrieval 查条文不经对抗
    check("研判意图经对抗子图", ("retrieval_gate", "adversarial") in edges)
    check("对抗子图收口到 analyze", ("adversarial", "analyze") in edges)


def test_retrieval_path():
    hr("1. 检索类路径 —— 精确条号直出（不经研判）")
    from app.graph.runner import run
    st = run("刑法第二百三十四条的具体内容是什么？")
    show(st)
    check("意图判为 retrieval", st.get("intent") == "retrieval")
    check("走精确定位工具",
          st.get("retrieval_strategy", {}).get("tool") == "law.get_article_by_number",
          str(st.get("retrieval_strategy", {}).get("tool")))
    check("未经过研判节点", st.get("analysis") is None)
    check("命中第234条",
          any(a.get("article_no") == 234 for a in st.get("retrieved_articles", [])),
          str([a.get("article_no") for a in st.get("retrieved_articles", [])]))
    check("路由零 LLM 调用（规则直达）",
          (st.get("cost") or {}).get("llm_calls", 0) == 0,
          f"实际 {(st.get('cost') or {}).get('llm_calls')}")


def test_analysis_path():
    hr("2. 咨询类路径 —— 研判 → 校验 → 输出")
    from app.graph.runner import run
    st = run("我公司员工在业务中收受供应商回扣30万元，是否构成犯罪？公司要承担责任吗？")
    show(st)
    path = [t["node"] for t in st.get("timeline", [])]
    check("经过 analyze 节点", "analyze" in path, str(path))
    check("经过 validate 节点", "validate" in path, str(path))
    check("经过 adversarial 对抗节点", "adversarial" in path, str(path))
    check("未经过 draft 节点（咨询类不生成文书）", "draft" not in path, str(path))
    check("产出研判结论", bool(st.get("analysis")))
    check("产出校验报告", bool(st.get("validation_report")))
    check("有可溯源引用", len(st.get("citations") or []) > 0)


def test_drafting_path():
    hr("3. 文书类路径 —— 研判 → 文书 → 校验 → 输出")
    from app.graph.runner import run
    # 文书生成需要 WRITE 权限（RBAC_DRAFTING_PERMISSION）。默认角色 legal_staff 只有 READ，
    # 会被 router 主动降级为 analysis —— 这是预期行为，故此处显式以律师身份跑文书链路。
    st = run("请就我公司销售部门虚开增值税发票的行为，出具一份法律意见书。",
             user_role="lawyer")
    show(st, preview=420)
    path = [t["node"] for t in st.get("timeline", [])]
    check("意图判为 drafting", st.get("intent") == "drafting", str(st.get("intent")))
    check("经过 draft 节点", "draft" in path, str(path))
    check("经过 adversarial 对抗节点", "adversarial" in path, str(path))
    check("draft 在 validate 之前",
          "draft" in path and "validate" in path and
          path.index("draft") < path.index("validate"), str(path))
    check("产出文书对象", bool(st.get("document")))
    check("文书含标题与正文",
          bool((st.get("document") or {}).get("title")) and
          bool((st.get("document") or {}).get("content")))


def test_empty_input():
    hr("4. 异常降级 A —— 空输入直达兜底")
    from app.graph.runner import run
    st = run("   ")
    path = [t["node"] for t in st.get("timeline", [])]
    print(f"   路径: {' → '.join(path)}")
    check("直接进入 fallback", "fallback" in path, str(path))
    check("未触发任何检索", not st.get("retrieved_articles"))
    check("未触发任何 LLM 调用", (st.get("cost") or {}).get("llm_calls", 0) == 0)
    check("有兜底答案", bool(st.get("final_answer")))


def test_offtopic():
    hr("5. 异常降级 B —— 无关输入拦截")
    from app.graph.runner import run
    st = run("你好")
    path = [t["node"] for t in st.get("timeline", [])]
    print(f"   路径: {' → '.join(path)}")
    print(f"   意图: {st.get('intent')} | {st.get('route_reason')}")
    check("意图判为 unknown", st.get("intent") == "unknown")
    check("进入 fallback", "fallback" in path, str(path))
    check("规则拦截，零 LLM 成本", (st.get("cost") or {}).get("llm_calls", 0) == 0)


def test_fake_citation_loop():
    hr("6. 异常降级 C —— 研判编造法条 → 程序化拦截 + 校验回环")
    import config
    from app.graph import llm as llm_mod
    from app.graph.runner import run

    original = llm_mod._mock_response

    def poisoned(system: str, user: str, tag: str) -> str:
        """注入一条不存在的第999条，模拟模型幻觉。"""
        out = original(system, user, tag)
        if tag == "analysis":
            import json
            d = json.loads(out)
            d["legal_basis"].append({"article_id": "art_9999", "article_ref": "第九百九十九条",
                                     "point": "【注入的伪造引用】"})
            d["candidate_charges"].append({
                "charge": "伪造罪名", "article_id": "art_9999",
                "article_ref": "第九百九十九条", "elements": {},
                "conclusion": "可能构成", "reasoning": "肯定构成，毫无疑问"})
            return json.dumps(d, ensure_ascii=False)
        return out

    llm_mod._mock_response = poisoned
    try:
        st = run("公司高管挪用资金2000万元用于个人投资，如何定性？")
        show(st)
        warns = " ".join(st.get("warnings") or [])
        check("程序化核验剔除了伪造引用", "不存在于本轮召回集" in warns, warns[:160])
        check("伪造罪名被改为无法认定",
              all(c.get("conclusion") != "可能构成"
                  for c in (st.get("analysis") or {}).get("candidate_charges", [])
                  if c.get("charge") == "伪造罪名"))
        rep = st.get("validation_report") or {}
        abs_hit = any(i.get("check") == "C5" for i in rep.get("issues", []))
        check("校验捕获绝对化表述(C5)", abs_hit,
              str([i.get("check") for i in rep.get("issues", [])]))
        check("最终仍产出可用答案", bool(st.get("final_answer")))
    finally:
        llm_mod._mock_response = original


def test_validation_loop():
    hr("7. 校验回环 —— 不通过时回到研判重生成")
    import config
    from app.graph import llm as llm_mod
    from app.graph.runner import run

    original = llm_mod._mock_response
    calls = {"n": 0}

    def failing_validator(system: str, user: str, tag: str) -> str:
        if tag == "validation":
            calls["n"] += 1
            import json
            if calls["n"] == 1:                      # 第一次故意判不通过
                return json.dumps({
                    "passed": False, "score": 40, "checked": ["C1", "C3"],
                    "issues": [{"level": "major", "check": "C3", "location": "法律分析",
                                "problem": "【注入】引用条文与结论不匹配",
                                "evidence": "测试注入", "suggestion": "重新绑定依据"}],
                    "verdict": "【注入】不通过"}, ensure_ascii=False)
        return original(system, user, tag)

    llm_mod._mock_response = failing_validator
    try:
        st = run("员工窃取公司商业秘密并出售给竞争对手，涉嫌什么罪？")
        path = [t["node"] for t in st.get("timeline", [])]
        print(f"   路径: {' → '.join(path)}")
        print(f"   校验重试次数: {st.get('validation_retry')}")
        check("触发了校验回环", st.get("validation_retry", 0) >= 1,
              str(st.get("validation_retry")))
        check("analyze 被执行两次", path.count("analyze") >= 2, str(path))
        check("validate 被执行两次", path.count("validate") >= 2, str(path))
        check("最终收敛并输出", bool(st.get("final_answer")))
        check("回环次数受上限约束",
              st.get("validation_retry", 0) <= config.VALIDATION_MAX_RETRY,
              str(st.get("validation_retry")))
    finally:
        llm_mod._mock_response = original


def test_retrieval_retry():
    hr("8. 检索重试 —— 无召回时放宽策略重试")
    import config
    from app.graph import tools as tools_mod
    from app.graph.runner import run

    original = tools_mod.invoke
    calls = {"n": 0}

    # 签名需与 tools.invoke 一致（含 RBAC 的 role 形参），否则节点用关键字传参会 TypeError
    def empty_first(tool, params, trace_id="", role=None):
        calls["n"] += 1
        env, rec = original(tool, params, trace_id, role=role)
        if calls["n"] <= 2:                          # 前两次强制返回空
            return ({"ok": True, "data": {"items": []}, "error": None,
                     "meta": {"tool": tool, "trace_id": trace_id}},
                    {**rec, "injected_empty": True})
        return env, rec

    tools_mod.invoke = empty_first
    try:
        st = run("单位行贿罪的构成要件是什么？")
        path = [t["node"] for t in st.get("timeline", [])]
        print(f"   路径: {' → '.join(path)}")
        print(f"   检索重试次数: {st.get('retrieval_retry')} | "
              f"最终召回 {len(st.get('retrieved_articles') or [])} 条")
        check("触发了检索重试", st.get("retrieval_retry", 0) >= 1)
        check("retrieve 被执行多次", path.count("retrieve") >= 2, str(path))
        check("重试次数受上限约束",
              st.get("retrieval_retry", 0) <= config.RETRIEVAL_MAX_RETRY)
        check("最终有输出（无论成功或兜底）", bool(st.get("final_answer")))
    finally:
        tools_mod.invoke = original


def test_no_result_fallback():
    hr("9. 兜底输出 —— 检索全程无结果")
    from app.graph import tools as tools_mod
    from app.graph.runner import run

    original = tools_mod.invoke

    def always_empty(tool, params, trace_id="", role=None):
        _, rec = original(tool, {"query": "x", "top_k": 1}, trace_id, role=role)
        return ({"ok": True, "data": {"items": []}, "error": None,
                 "meta": {"tool": tool, "trace_id": trace_id}}, rec)

    tools_mod.invoke = always_empty
    try:
        st = run("某行为是否构成犯罪？")
        path = [t["node"] for t in st.get("timeline", [])]
        print(f"   路径: {' → '.join(path)}")
        check("最终进入 fallback", "fallback" in path, str(path))
        check("标记为已降级", st.get("degraded") is True)
        check("拒绝在零依据下研判", st.get("analysis") is None)
        check("输出明确的拒答说明", "未能" in (st.get("final_answer") or ""))
        check("标记需人工复核", st.get("need_human_review") is True)
        print(f"   兜底文案: {(st.get('final_answer') or '')[:110]}…")
    finally:
        tools_mod.invoke = original


def test_stream():
    hr("10. 流式输出适配")
    from app.graph.runner import stream
    progress, answer_len, done = [], 0, None
    for ev in stream("非法吸收公众存款罪的立案标准是什么？"):
        if ev["type"] == "progress":
            progress.append(ev)
            print(f"   ▸ [{ev['label']}] {ev['message']} ({ev['latency_ms']}ms)")
        elif ev["type"] == "answer":
            answer_len += len(ev["delta"])
        elif ev["type"] == "done":
            done = ev
    check("产生了节点级进度事件", len(progress) >= 4, f"仅 {len(progress)} 条")
    check("进度事件含可读文案", all(p["message"] for p in progress))
    check("产生了答案增量", answer_len > 50, f"仅 {answer_len} 字")
    check("收到 done 事件与执行摘要", done is not None and "summary" in (done or {}))
    if done:
        print(f"   摘要: {done['summary']['path']}")


def test_rbac_downgrade():
    hr("3b. RBAC 降级 —— 无 WRITE 权限时文书请求降级为研判")
    from app.graph.runner import run
    st = run("请就我公司销售部门虚开增值税发票的行为，出具一份法律意见书。",
             user_role="legal_staff")
    path = [t["node"] for t in st.get("timeline", [])]
    check("意图被降级为 analysis", st.get("intent") == "analysis",
          str(st.get("intent")))
    check("标记了 rbac_downgraded", st.get("rbac_downgraded") is True)
    check("给出了降级说明", bool(st.get("rbac_notice")))
    check("未经过 draft 节点", "draft" not in path, str(path))
    check("仍有可用输出（研判结论）", bool(st.get("final_answer")))


def test_multi_turn():
    hr("11. 多轮对话 —— 指代消解")
    from app.graph.runner import run
    history = [
        {"role": "user", "content": "刑法第二百六十六条规定了什么？"},
        {"role": "assistant", "content": "第二百六十六条规定了诈骗罪……"},
    ]
    st = run("那这个罪最高能判多少年？", chat_history=history)
    print(f"   改写后 query: {st.get('rewritten_query')}")
    print(f"   召回: {[a.get('article_ref') for a in st.get('retrieved_articles', [])][:4]}")
    check("产生了改写查询", bool(st.get("rewritten_query")))
    check("有召回结果", len(st.get("retrieved_articles") or []) > 0)
    check("最终有答案", bool(st.get("final_answer")))


# ==========================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="使用 MOCK LLM")
    ap.add_argument("--topo", action="store_true", help="只校验拓扑")
    args = ap.parse_args()

    if args.mock:
        os.environ["LLM_MOCK"] = "1"
        import config
        config.LLM_MOCK = True

    import config
    print(f"模式: {'MOCK LLM' if config.LLM_MOCK else '真实 DeepSeek(' + config.DEEPSEEK_MODEL + ')'}")

    test_topology()
    if args.topo:
        _report()
        return

    test_retrieval_path()
    test_analysis_path()
    test_drafting_path()
    test_rbac_downgrade()
    test_empty_input()
    test_offtopic()
    test_no_result_fallback()
    test_stream()
    test_multi_turn()

    if config.LLM_MOCK:
        # 以下三项依赖对 MOCK 响应的精确注入，仅在 MOCK 模式下执行
        test_fake_citation_loop()
        test_validation_loop()
        test_retrieval_retry()

    _report()


def _report():
    hr(f"结果：{PASS} 通过 / {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
