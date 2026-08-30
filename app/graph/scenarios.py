# -*- coding: utf-8 -*-
"""
L2 · 核心业务场景注册表（阶段5）

把三个核心法律业务场景做成「配置驱动的薄层」，复用同一条编排链路
（retrieve → analyze → [draft] → validate → finalize），区别仅在：
  · 选用哪套 Agent 提示词（咨询 / 研判 / 通用）
  · 文书采用哪套结构化模板（辩护词要点 / 法律意见书 / 合规整改方案）
  · 末尾注入哪段免责声明

本模块是「场景 → 提示词 / 模板 / 免责声明」的唯一映射中心，
各 Agent 节点只调用 get_analyze_system / get_document_prompt / scenario_disclaimer，
不直接硬编码场景逻辑——这样新增场景或修改模板只需动这里。

依赖关系：本模块 import prompts / config；prompts 不反向依赖本模块，避免环。
"""
from __future__ import annotations

from typing import Dict, Optional

import config
from app.graph import prompts

# ---------------- 场景规范键 ----------------
SCENARIO_CONSULTATION = "consultation"        # 场景一：多轮刑事法律咨询
SCENARIO_RISK_ASSESSMENT = "risk_assessment"  # 场景二：刑事合规风险研判
SCENARIO_DOCUMENT = "document"                # 场景三：刑事法律文书辅助生成

# ---------------- 文书类型规范键（场景三） ----------------
DOC_DEFENSE_POINTS = "defense_points"         # 辩护词要点
DOC_LEGAL_OPINION = "legal_opinion"           # 法律意见书
DOC_COMPLIANCE_PLAN = "compliance_plan"       # 合规整改方案


# ==========================================================================
# 场景元信息
# ==========================================================================
SCENARIOS: Dict[str, Dict] = {
    SCENARIO_CONSULTATION: {
        "name": "多轮刑事法律咨询",
        "intent": "analysis",
        "desc": "连续追问、法条引用自动标注来源、回答末尾加合规免责声明",
        "analyze_prompt": "CONSULT_SYSTEM",
    },
    SCENARIO_RISK_ASSESSMENT: {
        "name": "刑事合规风险研判",
        "intent": "analysis",
        "desc": "行为描述→检索法条→分析风险点→输出风险等级/法条依据/整改建议",
        "analyze_prompt": "ASSESS_SYSTEM",
    },
    SCENARIO_DOCUMENT: {
        "name": "刑事法律文书辅助生成",
        "intent": "drafting",
        "desc": "辩护词要点/法律意见书/合规整改方案三类文书初稿，结构化模板+溯源",
        "doc_types": [DOC_DEFENSE_POINTS, DOC_LEGAL_OPINION, DOC_COMPLIANCE_PLAN],
    },
}


# ==========================================================================
# 场景三：文书结构化模板
# ==========================================================================
DOC_TEMPLATES: Dict[str, Dict] = {
    DOC_DEFENSE_POINTS: {
        "display": "辩护词要点",
        "structure": (
            "一、辩护观点摘要（无罪 / 罪轻 / 从轻减轻处罚的核心主张）\n"
            "二、事实与证据梳理（围绕指控事实，标注对辩护有利 / 不利之处）\n"
            "三、法律适用分析（逐条对应法条，论证定性或量刑情节，每段结论后紧跟条号）\n"
            "四、量刑情节与从宽理由（自首 / 立功 / 从犯 / 退赃退赔 / 谅解等，逐条绑定条号）\n"
            "五、辩护结论与请求事项"
        ),
    },
    DOC_LEGAL_OPINION: {
        "display": "法律意见书",
        "structure": (
            "一、委托事项与背景\n"
            "二、事实概述（客观陈述，不夹带评价）\n"
            "三、法律分析（法条依据 → 要件比对 → 结论，每段结论后紧跟条号）\n"
            "四、风险提示（明确风险等级及理由）\n"
            "五、处置建议（可执行、有优先级）\n"
            "六、声明与保留（存疑事项与免责声明）"
        ),
    },
    DOC_COMPLIANCE_PLAN: {
        "display": "合规整改方案",
        "structure": (
            "一、风险概述（对应罪名 / 风险点，绑定条号）\n"
            "二、合规差距分析（现状 vs 法条要求的差距）\n"
            "三、整改目标与原则\n"
            "四、整改措施清单（按优先级：制度 / 流程 / 人员 / 技术，每条标注对应法条依据）\n"
            "五、整改时间表与责任人\n"
            "六、长效机制与监督（防止复发的常态化管控）\n"
            "七、存疑事项与免责声明"
        ),
    },
}


# ==========================================================================
# doc_type 规范化
# ==========================================================================
def normalize_doc_type(raw: Optional[str]) -> Optional[str]:
    """
    把路由 Agent 返回的中文 doc_type 或 CLI 传入的规范键，统一成规范键。
    找不到精确匹配时用关键字兜底，仍找不到则原样返回（draft 回退默认模板）。
    """
    if not raw:
        return None
    raw_s = str(raw).strip()
    for key, meta in config.DOC_TYPES.items():
        if raw_s == key or raw_s == meta["display"] or raw_s in meta["aliases"]:
            return key
    # 关键字兜底
    if "辩护" in raw_s:
        return DOC_DEFENSE_POINTS
    if "整改" in raw_s or "合规" in raw_s:
        return DOC_COMPLIANCE_PLAN
    if "意见" in raw_s:
        return DOC_LEGAL_OPINION
    return raw_s


# ==========================================================================
# 场景解析：显式指定 > 意图推断 > 关键词推断
# ==========================================================================
_RISK_KEYWORDS = (
    "研判", "风险评估", "风险等级", "合规风险", "风险点",
    "风险研判", "合规研判", "风险分析", "风险排查",
)


def _mentions_risk(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in _RISK_KEYWORDS)


def resolve_scenario(
    scenario: Optional[str],
    intent: Optional[str],
    doc_type: Optional[str] = None,
    query: str = "",
) -> Optional[str]:
    """
    确定本次请求实际生效的业务场景。

    优先级：
      1. 调用方显式传入且在 SCENARIOS 内 → 直接采用（最高优先级，便于一键切换）
      2. drafting 意图 → document 场景
      3. analysis 意图 → 若 query 命中风险研判类关键词则为 risk_assessment，否则 consultation
      4. retrieval / unknown → None（不进入业务场景，直出法条原文）

    关闭 ENABLE_SCENARIO_ROUTING 时，analysis 一律回退通用研判（ANALYSIS_SYSTEM），
    等价于阶段3 行为，保证向后兼容与可观测。
    """
    if scenario in SCENARIOS:
        return scenario
    if intent == "drafting":
        return SCENARIO_DOCUMENT
    if intent == "analysis":
        if not config.ENABLE_SCENARIO_ROUTING:
            return None
        return (SCENARIO_RISK_ASSESSMENT
                if _mentions_risk(query) else SCENARIO_CONSULTATION)
    return None


# ==========================================================================
# 提示词 / 模板选择（Agent 节点只调这两个 + scenario_disclaimer）
# ==========================================================================
def get_analyze_system(scenario: Optional[str]) -> str:
    """按场景选择研判类提示词；None / 未知 → 通用 ANALYSIS_SYSTEM。"""
    if scenario == SCENARIO_CONSULTATION:
        return prompts.CONSULT_SYSTEM
    if scenario == SCENARIO_RISK_ASSESSMENT:
        return prompts.ASSESS_SYSTEM
    return prompts.ANALYSIS_SYSTEM


def get_document_prompt(doc_type: Optional[str]) -> str:
    """
    按 doc_type 选择文书模板，叠加到通用 DRAFT_SYSTEM 上返回最终系统提示词。
    要求：文书每处结论绑定条号，citations 含条号 + 原文片段（snippet）以支持溯源。
    """
    key = normalize_doc_type(doc_type)
    tpl = DOC_TEMPLATES.get(key, DOC_TEMPLATES[DOC_LEGAL_OPINION])
    extra = (
        "\n\n【本类文书结构化模板 —— 必须严格遵循下列章节结构，不得增删一级标题】\n"
        + tpl["structure"]
        + "\n\n【法条引用强制规范（可溯源）】\n"
        "- 文书中每一处法律判断后必须紧跟条号，形如”（参见《中华人民共和国刑法》第二百三十四条）”。\n"
        "- citations 数组中每条必须包含：article_id（逐字复制自研判依据）、article_ref（条号）、"
        "point（该条支撑的具体结论）、snippet（该条原文逐字片段，≤60 字，用于溯源核对）。\n"
        "- 禁止引入研判结论 legal_basis 之外的任何法条；禁止改写原文。\n\n"
        "【输出 JSON】\n"
        "{\n"
        '  "title": "文书标题（含文书类型，如《关于……的辩护词要点》）",\n'
        '  "sections": [{"heading": "章节标题", "content": "章节正文（可含换行）"}],\n'
        '  "citations": [{"article_id": "...", "article_ref": "第x条", "point": "...", "snippet": "原文片段"}],\n'
        '  "risk_statement": "风险提示的凝练表述",\n'
        '  "reserved_matters": ["保留/存疑事项，来自研判结论的 uncertainties"]\n'
        "}\n只输出 JSON，不要任何其他内容。"
    )
    return prompts.DRAFT_SYSTEM + extra


def scenario_disclaimer(scenario: Optional[str]) -> str:
    """按场景返回末尾免责声明。咨询场景额外强调『不替代专业律师意见』。"""
    if scenario == SCENARIO_CONSULTATION:
        return config.CONSULT_DISCLAIMER
    return config.LEGAL_DISCLAIMER
