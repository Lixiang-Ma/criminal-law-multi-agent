# -*- coding: utf-8 -*-
"""
L2 · adversarial 节点 —— 控辩对抗式多智能体（创新旗舰）

【职责边界】
本节点是「分析研判」之前的对抗推演增强层，插在 retrieval_gate 之后、analyze 之前。
它让同一个大模型分别扮演「控方（公诉视角）」与「辩方（辩护视角）」对同一事实域
展开对抗，再由合成节点提炼共识与分歧，把「争点焦点」交给下游 analyze 重点回应。

为什么是「同一模型 + 两套 system prompt」（人格化多智能体），而非两个物理模型：
  · 对抗的本质是观点碰撞，不是能力碰撞；同模型可复现、零额外成本；
  · config.ADVERSARIAL_MODEL 仍为可选开关——日后想让控辩用不同模型，一行配置即可。

【多轮辩论收敛（A 改造核心）】
旧版是「一次性并行跑控方/辩方/合成」三段，控方看不到辩方反驳，缺乏真正的对抗。
现改为迭代辩论环：
    第 1 轮：控方开题（无对手）→ 辩方针对控方立论反驳 → 合成裁判评估分歧度
    若分歧度 > 阈值 且 未达上限：控方针对辩方反驳再立论 → 进入下一轮辩方反驳……
合成裁判每轮给出 divergence_score（0=收敛，1=严重分歧），当其 ≤ 阈值即判定收敛、
提前结束辩论；否则跑到 ADVERSARIAL_MAX_ROUNDS 封顶。这把「工程级多 Agent」向
「对抗涌现」推进，且对抗制诉讼是法领域天然范式。

【鲁棒性设计（关键）】
  1. 开关关闭 / 已生成（幂等） / 无法条事实域 → 直接跳过，零副作用；
  2. 控方、辩方、合成三段各自 try/except 降级：任一段失败不影响其余段，
     双方都失败则整段跳过，主研判退化为「无对抗增强」——绝中断主链路；
  3. 任意一轮单端失败只终止辩论、保留已生成视图，绝不中断主链路；
  4. divergence_score 解析缺失时视为「未知（=1.0 不收敛）」，辩论跑到上限自然结束，不死循环；
  5. MOCK 模式自带多轮回合结构化返回，使 --mock 拓扑验证可跑通（llm 通用 mock 无控辩 tag）；
  6. 所有引用必须落在【参考法条】事实域内，禁止编造法条（与全链路约束一致）；
  7. 控辩引用不直接进最终 citation——最终引用的真伪由 analyze.verify_citations 把关，
     因此本节点引用瑕疵只影响焦点质量，不污染结论正确性；
  8. token / 调用次数经 cost reducer 累加，对抗开销全链路可观测。
"""
from __future__ import annotations

import json as _json
from typing import Any, Dict, List, Optional, Tuple

import config
from app.graph import prompts, tools
from app.graph.agents.base import call_llm_json, merge_usage, node, usage_patch
from app.graph.state import GraphState

# ==========================================================================
# System Prompt（人格化）
# ==========================================================================
PROSECUTION_SYSTEM = """你是一名资深公诉人视角的刑事法律分析助手。基于给定的【参考法条】与【参考判例】，从指控与入罪角度进行推演：
1. 本案最可能被认定的罪名及支撑法条；
2. 指控成立所需的关键事实与证据链；
3. 量刑倾向（从重 / 从轻情节）。
严格要求：
- 所有引用必须来自【参考法条】列表（使用其 id 与条号），禁止引用清单外的法条；
- 只做法律推演，不编造未提供的事实；
- 预判辩方最可能提出的争议点，并在输出中列出。
输出严格 JSON：{"charges":[{"charge":"罪名","article_id":"art_x","article_ref":"第x条","key_facts":["关键事实/证据"],"evidence_chain":"证据链概述"}],"sentencing_tendency":"量刑倾向说明","predicted_defense_challenges":["预判的辩方争议点"],"confidence":0.0}"""

DEFENSE_SYSTEM = """你是一名资深刑事辩护律师视角的法律分析助手。基于给定的【参考法条】与【参考判例】，从出罪与罪轻角度进行推演：
1. 定性层面可能存在的争议（此罪与彼罪、罪与非罪）；
2. 证据链中的缺口或薄弱环节；
3. 法定或酌定的从轻、减轻、免除处罚理由；
4. 法条适用的时间效力冲突（行为时与裁判时法律变动）；
5. 程序层面的合法性质疑（如管辖、取证程序）。
严格要求：
- 所有引用必须来自【参考法条】列表，禁止引用清单外法条；
- 只做法律推演，不编造事实；
- 对每一争议点给出建议的应对焦点。
输出严格 JSON：{"challenges":[{"type":"定性/证据/量刑/时效/程序","description":"说明","related_article":"条号或空","severity":"high/medium/low"}],"mitigation":["罪轻理由"],"prescription_issues":["程序问题"],"recommended_focus":"给主研判的建议重点","confidence":0.0}"""

SYNTHESIS_SYSTEM = """你是控辩对抗推演的合成裁判。综合【控方观点】与【辩方观点】，提炼：
1. 双方已无实质争议的共识部分；
2. 核心分歧点（需主研判 Agent 重点回应的争议）；
3. 给主研判 Agent 的建议关注焦点（最有价值的争点）；
4. 分歧度评分与自身置信度。
输出严格 JSON：{"consensus":["共识点"],"divergences":["核心分歧点"],"focus_for_analysis":["建议主研判重点回应的争点"],"divergence_score":0.0,"recommendation_confidence":0.0}
字段约定：
- divergence_score：0.0~1.0，表示控辩双方观点的分歧程度。0=双方高度一致/已收敛，1=严重分歧、争点尖锐。需结合双方论述实质判断，不可机械取中。
- recommendation_confidence：0.0~1.0，表示你对本轮提炼（共识/分歧/焦点）的把握程度。"""


# ==========================================================================
# User 构造
# ==========================================================================
def _fact_block(state: GraphState) -> str:
    """组装「事实域」供控辩双方引用。format_articles 会自动跳过判例（只渲染法条）。"""
    arts = state.get("retrieved_articles") or []
    prec = state.get("case_precedents") or []
    parts = ["【参考法条】（你唯一可引用的法律依据）\n" + prompts.format_articles(arts)]
    if prec:
        parts.append("【参考判例】\n" + prompts.format_precedents(prec))
    return "\n\n".join(parts)


def _opponent_block(role_label: str, opposer: Dict[str, Any]) -> str:
    """把对方最新观点注入本方 prompt，使其针对性反驳而非自说自话。"""
    opp_s = _json.dumps(opposer, ensure_ascii=False)
    return (
        f"\n\n【{role_label}的最新观点（请逐点针对性回应/反驳，不要回避其论点）】\n{opp_s}"
    )


def build_prosecution_user(state: GraphState, opposer: Optional[Dict[str, Any]] = None) -> str:
    q = state.get("user_query") or ""
    facts = state.get("case_facts") or ""
    body = (
        f"【用户问题】{q}\n"
        f"【案情补充】{facts or '（无）'}\n\n"
        f"{_fact_block(state)}\n\n"
        "请以上述事实域为基础，输出控方视角的推演 JSON。"
    )
    if opposer is not None:
        body += _opponent_block("辩方", opposer)
    return body


def build_defense_user(state: GraphState, opposer: Optional[Dict[str, Any]] = None) -> str:
    q = state.get("user_query") or ""
    facts = state.get("case_facts") or ""
    body = (
        f"【用户问题】{q}\n"
        f"【案情补充】{facts or '（无）'}\n\n"
        f"{_fact_block(state)}\n\n"
        "请以上述事实域为基础，输出辩方视角的推演 JSON。"
    )
    if opposer is not None:
        body += _opponent_block("控方", opposer)
    return body


def build_synthesis_user(pros: Dict[str, Any], defe: Dict[str, Any]) -> str:
    pros_s = _json.dumps(pros, ensure_ascii=False) if pros else "（控方观点缺失）"
    defe_s = _json.dumps(defe, ensure_ascii=False) if defe else "（辩方观点缺失）"
    return (
        f"【控方观点】\n{pros_s}\n\n"
        f"【辩方观点】\n{defe_s}\n\n"
        "请综合双方观点，输出合成 JSON（含 divergence_score 与 recommendation_confidence）。"
    )


# ==========================================================================
# 分段执行（各自降级）
# ==========================================================================
def _run_side(
    state: GraphState, side: str, opposer: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, int]]]:
    """执行控方或辩方一端。失败返回 (None, None)，由调用方决定降级。

    opposer 为对方最新观点（辩论轮次 >1 时传入），使本方针对性反驳。
    """
    if side == "prosecution":
        sys_p, user_p = PROSECUTION_SYSTEM, build_prosecution_user(state, opposer)
    else:
        sys_p, user_p = DEFENSE_SYSTEM, build_defense_user(state, opposer)
    data, usage, err = call_llm_json(
        sys_p, user_p,
        tag=side,
        temperature=config.ADVERSARIAL_TEMPERATURE,
        max_tokens=config.ADVERSARIAL_MAX_TOKENS,
        model=config.ADVERSARIAL_MODEL,
    )
    if err:
        return None, None
    return data, usage


def _synthesize(
    pros: Optional[Dict[str, Any]], defe: Optional[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, int]]]:
    if not pros and not defe:
        return None, None
    data, usage, err = call_llm_json(
        SYNTHESIS_SYSTEM, build_synthesis_user(pros, defe),
        tag="synthesis",
        temperature=config.ADVERSARIAL_TEMPERATURE,
        max_tokens=config.ADVERSARIAL_MAX_TOKENS,
        model=config.ADVERSARIAL_MODEL,
    )
    if err:
        return None, None
    return data, usage


def _usage_patch(usages: List[Dict[str, int]]) -> Dict[str, Any]:
    """把多端 usage 列表合并成 cost 增量补丁。"""
    if not usages:
        return {}
    return usage_patch(merge_usage(*usages))


def _extract_divergence(summary: Optional[Dict[str, Any]]) -> Optional[float]:
    """从合成结果取分歧度；缺失/非法 → None（调用方按『未知=不收敛』处理）。"""
    if not summary:
        return None
    try:
        v = float(summary.get("divergence_score"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, v))


# ==========================================================================
# MOCK 结构化返回（多轮回合，使 --mock 拓扑验证可跑通）
# ==========================================================================
def _mock_side(side: str, round_no: int, opposer: Optional[Dict[str, Any]],
               law: List[Dict[str, Any]]) -> Dict[str, Any]:
    first_id = (law[0].get("article_id") or "art_0") if law else "art_0"
    first_ref = (law[0].get("article_ref") or "第一条") if law else "第一条"
    if side == "prosecution":
        return {
            "charges": [{"charge": f"[MOCK]指控罪名（第{round_no}轮）", "article_id": first_id,
                         "article_ref": first_ref, "key_facts": ["[MOCK]关键事实"],
                         "evidence_chain": "[MOCK]证据链"}],
            "sentencing_tendency": "[MOCK]从重/从轻倾向",
            "predicted_defense_challenges": ["[MOCK]预判辩方争议"],
            "confidence": 0.6,
        }
    return {
        "challenges": [{"type": "定性", "description": f"[MOCK]定性争议（第{round_no}轮）",
                        "related_article": first_ref, "severity": "medium"}],
        "mitigation": ["[MOCK]罪轻理由"],
        "prescription_issues": [],
        "recommended_focus": "[MOCK]建议重点",
        "confidence": 0.6,
    }


def _mock_synthesis(round_no: int, pros: Dict[str, Any], defe: Dict[str, Any]) -> Dict[str, Any]:
    # 分歧度随轮次递减，便于演示「第 2 轮即收敛」的提前终止路径
    div = max(0.1, 1.0 - 0.4 * round_no)
    return {
        "consensus": ["[MOCK]共识点"],
        "divergences": ["[MOCK]核心分歧"],
        "focus_for_analysis": ["[MOCK]建议主研判重点回应"],
        "divergence_score": div,
        "recommendation_confidence": min(0.95, 0.6 + 0.1 * round_no),
    }


def _mock_debate(state: GraphState, law: List[Dict[str, Any]]) -> Dict[str, Any]:
    """MOCK 模式多轮回合：模拟控方开题→辩方反驳→合成判收敛，直到收敛或达上限。"""
    max_rounds = config.ADVERSARIAL_MAX_ROUNDS
    threshold = config.ADVERSARIAL_DIVERGENCE_THRESHOLD
    transcript: List[Dict[str, Any]] = []

    pros = _mock_side("prosecution", 1, None, law)
    transcript.append({"round": 1, "role": "prosecution", "view": pros})
    final_round = 1
    divergence: Optional[float] = None
    summary: Optional[Dict[str, Any]] = None
    defe: Optional[Dict[str, Any]] = None

    for r in range(1, max_rounds + 1):
        defe = _mock_side("defense", r, pros, law)
        transcript.append({"round": r, "role": "defense", "view": defe})
        summary = _mock_synthesis(r, pros, defe)
        transcript.append({"round": r, "role": "synthesis", "view": summary})
        divergence = summary["divergence_score"]
        final_round = r
        if divergence <= threshold:
            break
        if r < max_rounds:
            pros = _mock_side("prosecution", r + 1, defe, law)
            transcript.append({"round": r + 1, "role": "prosecution", "view": pros})
        else:
            break

    return {
        "prosecution_view": pros,
        "defense_view": defe,
        "adversarial_summary": summary,
        "adversarial_rounds": final_round,
        "adversarial_divergence": divergence if divergence is not None else 1.0,
        "adversarial_transcript": transcript,
    }


# ==========================================================================
# 规则兜底：LLM 失败时从控方立论推导基础辩方视角
# ==========================================================================
def _fallback_defense(pros: Optional[Dict[str, Any]],
                      law: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """LLM 调用失败时的规则兜底：从控方指控推导基础辩方争议点。

    不是真正的"辩方推演"，但保证对抗卡有辩方列、主研判能拿到争点焦点，
    而不是空着让用户看到"辩方视图未产出"。
    """
    if not pros:
        return None
    charges = pros.get("charges") or []
    challenges = []
    for c in charges:
        if not isinstance(c, dict):
            continue
        charge_name = c.get("charge", "指控罪名")
        ref = c.get("article_ref", "")
        challenges.append({
            "type": "定性",
            "description": f"就「{charge_name}」的定性可能存在争议——需审查事实是否完全符合该罪的构成要件，"
                           f"考虑是否存在此罪与彼罪、罪与非罪的界限问题",
            "related_article": ref,
            "severity": "medium",
        })
        # 证据链薄弱环节
        challenges.append({
            "type": "证据",
            "description": f"审查「{charge_name}」指控所依赖的关键事实与证据链是否完整，"
                           f"是否存在合理怀疑空间",
            "related_article": ref,
            "severity": "low",
        })
    if not challenges:
        challenges.append({
            "type": "定性",
            "description": "对控方指控的定性存在争议，需审查构成要件匹配度",
            "related_article": "",
            "severity": "medium",
        })
    return {
        "challenges": challenges,
        "mitigation": [
            "自首/如实供述（如存在）",
            "退赃退赔/取得谅解（如存在）",
            "从犯/次要作用（如存在）",
            "初犯/偶犯（如存在）",
        ],
        "prescription_issues": [],
        "recommended_focus": "重点审查事实与构成要件的匹配度；关注法定与酌定量刑情节",
        "confidence": 0.3,
    }


def _fallback_synthesis(pros: Optional[Dict[str, Any]],
                        defe: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """合成 LLM 失败时的规则兜底：从双方观点推导基础共识与分歧。"""
    if not pros and not defe:
        return None
    divergences = []
    if pros and defe:
        pros_charges = [c.get("charge", "") for c in (pros.get("charges") or []) if isinstance(c, dict)]
        def_challenges = [c.get("type", "") for c in (defe.get("challenges") or []) if isinstance(c, dict)]
        if pros_charges:
            divergences.append(f"控方指控「{'、'.join(pros_charges)}」，辩方就定性/证据提出{'、'.join(def_challenges) or '争议'}")
        if defe.get("mitigation"):
            divergences.append("辩方提出罪轻理由，需主研判核实从宽情节是否成立")
    return {
        "consensus": ["双方均基于同一事实域进行推演" ] if (pros and defe) else [],
        "divergences": divergences or ["控辩双方就案件定性与量刑存在争议"],
        "focus_for_analysis": ["审查构成要件匹配度", "评估法定与酌定量刑情节", "核实证据链完整性"],
        "divergence_score": 0.5,
        "recommendation_confidence": 0.3,
    }


# ==========================================================================
# 主节点
# ==========================================================================
@node("adversarial", critical=False)
def adversarial_node(state: GraphState) -> Dict[str, Any]:
    # 1) 开关关闭 → 跳过（保留零成本直通）
    if not config.ADVERSARIAL_ENABLED:
        return {}

    # 2) 幂等：已生成则跳过（续跑 / 重入不重复消耗 token）
    if state.get("adversarial_summary") or state.get("prosecution_view"):
        return {}

    # 3) 无法条事实域 → 跳过（正常不应发生：retrieval_gate 已拦截零法条）
    law = tools.law_articles(state.get("retrieved_articles") or [])
    if not law:
        return {"warnings": ["adversarial 跳过：无法条事实域"]}

    # 4) MOCK 模式：直接返回结构化多轮回合，不触达 llm
    if config.LLM_MOCK:
        return _mock_debate(state, law)

    # 5) 真实调用：多轮辩论收敛
    max_rounds = config.ADVERSARIAL_MAX_ROUNDS
    threshold = config.ADVERSARIAL_DIVERGENCE_THRESHOLD
    warnings: List[str] = []
    usages: List[Dict[str, int]] = []
    transcript: List[Dict[str, Any]] = []

    # 控方开题（首轮无对手）
    pros, u1 = _run_side(state, "prosecution", opposer=None)
    if u1:
        usages.append(u1)
    if pros is None:
        # 控方彻底失败：退化为「仅辩方」单视角，再不行则整段跳过
        defe, u2 = _run_side(state, "defense", opposer=None)
        if u2:
            usages.append(u2)
        summary, u3 = _synthesize(None, defe)
        if u3:
            usages.append(u3)
        if defe is None and summary is None:
            return {"warnings": ["控辩双方生成均失败，跳过对抗增强（主研判使用原始事实域）"],
                    **_usage_patch(usages)}
        patch: Dict[str, Any] = {}
        if defe:
            patch["defense_view"] = defe
        if summary:
            patch["adversarial_summary"] = summary
        patch["warnings"] = ["控方观点生成失败，退化为仅辩方视角"]
        patch["adversarial_rounds"] = 0
        patch["adversarial_divergence"] = 1.0
        patch["adversarial_transcript"] = transcript
        patch.update(_usage_patch(usages))
        return patch

    transcript.append({"round": 1, "role": "prosecution", "view": pros})
    final_round = 1
    summary = None
    divergence = None

    for r in range(1, max_rounds + 1):
        # 辩方针对控方最新立论反驳
        defe, u2 = _run_side(state, "defense", opposer=pros)
        if u2:
            usages.append(u2)
        if defe is None:
            # 规则兜底：LLM 失败时从控方立论推导基础辩方视角，确保对抗卡不缺辩方列
            defe = _fallback_defense(pros, law)
            warnings.append(f"辩方 LLM 调用失败，已用规则兜底生成基础辩方视角（第{r}轮）")
        transcript.append({"round": r, "role": "defense", "view": defe})

        # 合成裁判 + 分歧度评估
        summary, u3 = _synthesize(pros, defe)
        if u3:
            usages.append(u3)
        if summary is None:
            # 合成 LLM 失败时用规则兜底，保证 summary 非空、rounds 不为 0
            summary = _fallback_synthesis(pros, defe)
            warnings.append(f"合成裁判 LLM 调用失败，已用规则兜底（第{r}轮）")
        transcript.append({"round": r, "role": "synthesis", "view": summary})
        divergence = _extract_divergence(summary)
        final_round = r

        # 收敛判定：分歧度足够低即提前结束辩论（+1e-6 容差，规避 0.30000000000000004 这类浮点抖动导致模型恰好返回阈值时不收敛）
        if divergence is not None and divergence <= threshold + 1e-6:
            break

        # 未收敛且未达上限：控方针对辩方反驳再立论，进入下一轮
        if r < max_rounds:
            new_pros, u4 = _run_side(state, "prosecution", opposer=defe)
            if u4:
                usages.append(u4)
            if new_pros is None:
                warnings.append("控方反驳回合失败，停止辩论（保留当前分歧）")
                break
            pros = new_pros
            transcript.append({"round": r + 1, "role": "prosecution", "view": pros})
        else:
            break

    patch = {}
    if pros:
        patch["prosecution_view"] = pros
    if defe:
        patch["defense_view"] = defe
    if summary:
        patch["adversarial_summary"] = summary
    patch["adversarial_rounds"] = final_round
    patch["adversarial_divergence"] = divergence if divergence is not None else 1.0
    patch["adversarial_transcript"] = transcript
    if warnings:
        patch["warnings"] = warnings
    patch.update(_usage_patch(usages))
    return patch
