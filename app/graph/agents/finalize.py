# -*- coding: utf-8 -*-
"""
L2 · finalize 节点 —— 结果装配与审计收口

职责：把结构化的 analysis / document 渲染成面向用户的最终文本，
装配可溯源引用清单，汇总全链路耗时与成本。

一个刻意的设计：**校验未通过但已达重试上限时，仍然输出内容，
但在最显眼的位置加上未通过标记与具体问题清单**。
直接吞掉结果对用户毫无帮助——他既拿不到答案，也不知道为什么。
把"系统认为哪里可能有问题"如实告知，用户才能自己决定要不要采信。
透明度本身就是法律 AI 可信度的一部分。
"""
from __future__ import annotations

from typing import Any, Dict, List

import config
from app.graph import scenarios, tools
from app.graph.agents.base import node
from app.graph.state import GraphState, total_latency_ms


def _join_list(val: Any) -> str:
    """把数据集里的列表字段（罪名/刑期/罚金）拼成「、」分隔串，避免裸列表 repr。"""
    if val in (None, "", []):
        return "—"
    if isinstance(val, list):
        items = [str(x) for x in val if x not in (None, "")]
        return "、".join(items) if items else "—"
    return str(val)


@node("finalize")
def finalize_node(state: GraphState) -> Dict[str, Any]:
    parts: List[str] = []
    report = state.get("validation_report") or {}
    passed = state.get("validation_passed", False)

    # 阶段5：解析本次生效的业务场景，驱动免责声明与溯源呈现
    eff_scenario = scenarios.resolve_scenario(
        state.get("scenario"), state.get("intent"),
        state.get("doc_type"), state.get("user_query"),
    )

    # ---------- 复核退回：直接以「不予出具」说明替换正文 ----------
    # 退回后原报告不得继续留在对话里被使用——用退回说明覆盖 final_answer，
    # 而非把原正文照常发出去再附一行横幅。
    if state.get("human_review_action") == "reject":
        return _finalize_reject(state, eff_scenario)

    # ---------- 校验未通过的显式警示 ----------
    if report and not passed:
        blocking = [i for i in (report.get("issues") or [])
                    if i.get("level") in ("fatal", "major")]
        parts.append(
            f"> ⚠️ **合规校验未通过（得分 {report.get('score', 0)}/100）**，"
            f"以下内容存在下列问题，请务必人工复核后再使用：\n"
            + "\n".join(f"> - [{i.get('level')}] {i.get('problem')}" for i in blocking[:5])
        )
        parts.append("")

    intent = state.get("intent")
    doc = state.get("document")
    ana = state.get("analysis")

    if doc and doc.get("content"):
        parts.append(doc["content"])
        raw_citations = list(doc.get("citations") or [])
    elif ana:
        parts.append(_render_analysis(ana, state))
        raw_citations = list(ana.get("legal_basis") or [])
    else:
        parts.append(_render_articles_only(state))
        raw_citations = [{"article_id": a.get("article_id"),
                          "article_ref": a.get("article_ref"), "point": "检索召回"}
                         for a in (state.get("retrieved_articles") or [])]

    # ---------- 权限降级提示 ----------
    # 用户要的是文书、系统只给了研判，必须说清楚原因，否则看起来像"能力不行"
    if state.get("rbac_downgraded") and state.get("rbac_notice"):
        parts.append("")
        parts.append(f"> 🔒 {state['rbac_notice']}")

    # ---------- 人工复核留痕 ----------
    # 改造前这里只有一句"已标记为需人工复核"的免责声明，谁看了、结论是什么全无记录。
    # 现在链路会真的停在 human_review 等人（见 agents/human_review.py），
    # 所以此处渲染的是**复核事实**：谁批的、批的什么、还需不需要继续处理。
    review_action = state.get("human_review_action")
    if review_action:
        parts.append("")
        parts.append(_render_review_trace(review_action, state))
    elif state.get("need_human_review"):
        parts.append("")
        parts.append("> 🔴 **本结论已标记为需人工复核**"
                     "（高风险等级 / 校验未通过 / 系统降级），请由执业律师确认后使用。")

    # ---------- 相关判例参考（知识扩面） ----------
    # 判例卡片已截断：案情摘要（Fact）作为主体展示（类案相似度依据），判决结果压成一行，
    # 不灌入长篇判决原文，避免淹没主答案。关联法条仅展示现行《刑法》有效条号。
    # 注意：此处的渲染已与前端「类案检索」面板对齐（案情为主体 + 列表字段「、」拼接）。
    #
    # 【意图分流】drafting 场景下判例已由 draft 节点内联引注进文书正文，
    # 此处不再追加独立的"八、相关判例参考"章节（避免与正文引注重复）。
    # 仅 analysis（研判咨询）等意图保留截断后的附录式参考；retrieval/unknown 因判例为空本就不显示。
    precedents = state.get("case_precedents") or []
    if precedents and intent != "drafting":
        parts.append("")
        parts.append("## 八、相关判例参考")
        parts.append("> 以下为历史相似判例，仅供类案同判参考，不构成法律意见：")
        for idx, pc in enumerate(precedents, 1):
            arts = pc.get("law_articles") or []
            art_refs = "、".join(f"第{a}条" for a in arts) if arts else "（未标注）"
            crime = _join_list(pc.get("crime_type"))
            sentence = _join_list(pc.get("sentence"))
            fine = _join_list(pc.get("fine"))
            # 案情摘要（Fact）才是类案相似度的依据，作为主体展示；超长截断以防淹没主答案
            fact = pc.get("fact") or ""
            fact_max = 200
            fact_disp = fact[:fact_max] + ("…（案情摘要已截断）" if len(fact) > fact_max else "")
            verdict = (pc.get("judgment_snippet") or "").strip()
            # 判决结果行：结构化刑期/罚金（罚金值本身已含「罚金」前缀，避免重复），
            # 末尾追加判决书主文原句（含缓刑/退赔等结构化字段可能缺失的信息）
            vp = []
            if sentence != "—":
                vp.append(f"判处 {sentence}")
            if fine != "—":
                vp.append(fine)
            if not vp:
                vp.append("（未提取到量刑信息）")
            if verdict:
                vp.append(verdict)
            parts.append(
                f"\n### 判例 {idx} · {crime}（{pc.get('case_id', '')}）\n"
                f"- 关联法条：{art_refs}\n"
                f"- 案情摘要：{fact_disp or '—'}\n"
                f"- 判决结果：{'；'.join(vp)}"
            )

    answer = "\n".join(parts).strip()

    # ---------- 合规免责声明（场景化） ----------
    # 通用声明始终保留；咨询场景额外追加「不替代专业律师意见」专项提示。
    general = config.LEGAL_DISCLAIMER
    special = scenarios.scenario_disclaimer(eff_scenario)  # 咨询→专项提示；其余→通用声明
    disclaimer_block = ""
    if general not in answer:
        disclaimer_block += "\n\n---\n" + general
    if special and special != general and special not in answer:
        disclaimer_block += "\n\n" + special
    answer += disclaimer_block

    # ---------- 可溯源引用（条号 + 原文片段） ----------
    citations = tools.build_traceable_citations(
        raw_citations, state.get("retrieved_articles") or []
    )

    return {
        "final_answer": answer,
        "citations": citations,
        "scenario": eff_scenario,
        "cost": {"latency_ms": total_latency_ms(state)},
    }


def _finalize_reject(state: GraphState, eff_scenario: str) -> Dict[str, Any]:
    """
    复核退回：原结论不予出具。

    返回「退回说明」而非正文，确保原报告不会以可用形态留在对话里。
    复核意见原样附上，便于用户/审计追溯"为什么被打回"。
    """
    feedback = (state.get("human_feedback") or "").strip()
    lines = [
        "# 复核退回 · 本结论不予出具",
        "",
        "> ⛔ **本结论经执业律师复核退回，不予出具，请勿对外使用以上内容。**",
    ]
    if feedback:
        lines.append("")
        lines.append(f"复核意见：{feedback}")
    general = config.LEGAL_DISCLAIMER
    special = scenarios.scenario_disclaimer(eff_scenario)
    block = ""
    joined = "\n".join(lines)
    if general and general not in joined:
        block += "\n\n---\n" + general
    if special and special != general and special not in joined:
        block += "\n\n" + special
    answer = joined.strip() + block
    return {
        "final_answer": answer,
        "citations": [],
        "scenario": eff_scenario,
        "cost": {"latency_ms": total_latency_ms(state)},
    }


def _render_review_trace(action: str, state: GraphState) -> str:
    """
    渲染人工复核留痕。

    法律文书的价值一半在于"谁为它负责"，因此这里必须把复核动作、复核意见
    原样写进最终答案，而不是只给一个绿色对勾。三种动作的语气也要区分：
    approve 是背书，revise 是附条件，reject 是明确不予出具。
    """
    feedback = (state.get("human_feedback") or "").strip()
    if action == "approve":
        head = "> ✅ **已通过执业律师人工复核**，可按本结论使用。"
    elif action == "revise":
        if state.get("revision_active"):
            # 正处于修改回环：当前展示的是"按意见重新生成、待再次复核"的版本
            head = "> 🔄 **已根据复核意见重新生成，请再次复核后再决定是否出具。**"
        else:
            # 达修改上限后的最终版本：不再自动重生成，由复核人手动判断出具/退回
            cap = config.HITL_MAX_REVISE_ROUNDS
            head = ("> 🟠 **人工复核意见：需修改后使用**"
                    f"（已累计修改 {state.get('revise_count', 0)} 轮，达到上限 {cap} 轮，"
                    f"本轮不再自动重生成，请据此手动调整后决定出具/退回）。")
    else:  # reject（理论上不会走到这里，reject 已在 _finalize_reject 提前返回）
        head = "> ⛔ **人工复核未通过：本结论不予出具**。请勿对外使用以上内容。"
    return head + (f"\n>\n> 复核记录：{feedback}" if feedback else "")


def _render_analysis(ana: Dict[str, Any], state: GraphState) -> str:
    """研判结论 → 用户可读文本（咨询类的主输出形态）。"""
    L: List[str] = []
    if ana.get("fact_summary"):
        L += ["## 一、事实梳理", str(ana["fact_summary"]), ""]

    charges = ana.get("candidate_charges") or []
    if charges:
        L.append("## 二、罪名分析")
        for c in charges:
            if not isinstance(c, dict):
                continue
            L.append(f"### {c.get('charge', '（未命名）')} "
                     f"（{c.get('article_ref', '依据缺失')}）")
            L.append(f"**结论：{c.get('conclusion', '未给出')}**")
            el = c.get("elements") or {}
            if isinstance(el, dict) and el:
                L.append("")
                L.append("| 构成要件 | 比对情况 |")
                L.append("|---|---|")
                for k, v in el.items():
                    L.append(f"| {k} | {str(v).replace('|', '/')} |")
            if c.get("reasoning"):
                L += ["", f"理由：{c['reasoning']}"]
            L.append("")

    if ana.get("sentencing_reference"):
        L += ["## 三、量刑参考（照录法条）", str(ana["sentencing_reference"]), ""]

    advice = ana.get("compliance_advice") or []
    if advice:
        L.append("## 四、合规处置建议")
        L += [f"{i}. {a}" for i, a in enumerate(advice, 1)]
        L.append("")

    unc = ana.get("uncertainties") or []
    if unc:
        L.append("## 五、存疑事项（依据不足，不作认定）")
        L += [f"- {u}" for u in unc]
        L.append("")

    if ana.get("risk_level"):
        icon = {"high": "🔴 高", "medium": "🟠 中", "low": "🟢 低"}.get(ana["risk_level"], "")
        L += [f"## 六、风险等级：{icon}", str(ana.get("risk_reason", "")), ""]

    basis = ana.get("legal_basis") or []
    if basis:
        art_by_id = {a.get("article_id"): a for a in
                     (state.get("retrieved_articles") or []) if a.get("article_id")}
        L.append("## 七、法律依据")
        for b in basis:
            if isinstance(b, dict):
                ref = b.get("article_ref") or (art_by_id.get(b.get("article_id")) or {}).get("article_ref")
                line = f"- 《中华人民共和国刑法》{ref}（{b.get('article_id', '')}）：{b.get('point', '')}"
                art = art_by_id.get(b.get("article_id")) or {}
                if art.get("text"):
                    line += f"\n  原文片段：{art['text'][:config.MCP_SNIPPET_MAX_CHARS]}"
                L.append(line)
    else:
        L.append("## 七、法律依据\n本次未能绑定有效法条依据，上述内容不得作为决策基础。")

    return "\n".join(L)


def _render_articles_only(state: GraphState) -> str:
    """检索类意图的主输出形态：直出法条原文，不加任何模型解读。"""
    articles = tools.law_articles(state.get("retrieved_articles") or [])
    if not articles:
        return config.FALLBACK_ANSWER

    L = [f"根据您的问题，在《中华人民共和国刑法》中检索到以下 {len(articles)} 条相关规定：", ""]
    for i, a in enumerate(articles, 1):
        tag = "（上下文）" if a.get("_is_context") else ""
        L.append(f"### {i}. {a.get('article_ref', '')}{tag}")
        if a.get("hierarchy_path"):
            L.append(f"*所属：{a['hierarchy_path']}*")
        L.append("")
        L.append(a.get("text", ""))
        L.append("")
    return "\n".join(L)
