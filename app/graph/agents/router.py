# -*- coding: utf-8 -*-
"""
L2 · router 节点 —— 意图识别

采用【规则前置 + LLM 兜底】的混合策略，而不是无脑全交给 LLM：

  · 规则能确定判定的（明确出现"第234条"、明确说"出具一份法律意见书"），
    直接判定并返回。省一次 LLM 往返（约 1~2s）、省 token、且结果 100% 稳定。
  · 规则判不了的（描述一段案情，意图模糊），才交给 LLM。

这不是偷懒，而是工程判断：路由是每个请求的必经之路，
在这里省下的延迟和成本会被放大到全站；而路由错误的代价又很高
（把文书请求判成咨询，用户拿不到文书）。所以要"能确定就别猜"。
LLM 失败时还会退回纯规则判定，保证路由节点永不阻塞主链路。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

import config
from app.graph import prompts
from app.graph.agents.base import call_llm_json, node, usage_patch
from app.graph.state import GraphState
from app.security import rbac

# ---- 规则特征 ----
# 法名前缀：允许「刑法234条」这类省略「第」的写法，但必须与法名同现才算条号
_LAW_PREFIX = r"(?:《?\s*(?:中华人民共和国)?\s*(?:刑法|刑事诉讼法|刑诉法)\s*》?)"

# 条号：覆盖「第234条」「第二百三十四条」「刑法234条」「第266条之一」
#
# 【历史 bug】旧写法是 r"第?\s*(...)\s*条"，第 字可选、且没有任何上下文约束，
# 于是口语量词被当成条号：
#   "合同里有三条风险点" → 命中"三条" → 第3条
#   "共3条建议"          → 命中"3条"  → 第3条
#   "一条规定"           → 命中"一条" → 第1条
# 后果最严重的地方在于：命中即走 query_type_hint="precise_article" →
# 规则直达 law.get_article_by_number，绕开语义检索、且 confidence_of 对精确定位
# 一律返回 1.0——系统会把完全错误的条文以【最高置信】呈现，且没有任何兜底。
#
# 修正策略：条号必须有【限定词】才成立，两个分支二选一：
#   A. 带「第」或以法名限定（"第234条" / "刑法234条" / "第二百三十四条"）
#   B. 裸中文数字且 ≥2 字（"二百三十四条"）——口语量词几乎都是单字（三/几/十/百），
#      2 字以上的裸数字串基本只可能是条号引用，故放行。
# 落空的代价是可控的：规则判不了就交给 LLM 兜底（router 本就有这条路径）。
RE_ARTICLE_NO = re.compile(
    r"(?:(?<![0-9])第|" + _LAW_PREFIX + r")\s*([0-9]{1,3}|[一二三四五六七八九十百零]{1,8})"
    r"\s*条(?:之[一二三四五六七八九十]+)?"
    r"|(?<![一二三四五六七八九十百零])([一二三四五六七八九十百零]{2,8})"
    r"\s*条(?:之[一二三四五六七八九十]+)?"
)


def article_no_raw(text: str) -> Optional[str]:
    """抽取条号原文（"234" / "二百三十四"）；无匹配返回 None。

    两个分支各有一个捕获组，这里统一取非空的那个，调用方不必关心分支细节。
    """
    m = RE_ARTICLE_NO.search(text or "")
    if not m:
        return None
    return next((g for g in m.groups() if g), None)
# 范围限定：编/章/节
RE_SCOPE = re.compile(r"(总则|分则|第[一二三四五六七八九十百]+章|第[一二三四五六七八九十百]+节|[\u4e00-\u9fa5]{2,10}罪(?:这一?章|章))")
# 文书类：动词 + 文种，两者都出现才算，避免"我看了一份意见书"被误判
RE_DOC_VERB = re.compile(r"(出具|起草|拟一?份|写一?份|生成一?份|草拟|帮我?写|做一?份|制作)")
RE_DOC_TYPE = re.compile(r"(法律意见书|合规建议函|风险提示函|尽职调查意见|法律分析报告|合规报告|律师函|内部报告|意见书|建议函|提示函)")
# 咨询/研判特征：出现行为描述或定性诉求
RE_ANALYSIS = re.compile(r"(是否构成|构成什么罪|涉嫌|判几年|量刑|如何定性|有没有刑事风险|会不会犯罪|合规风险|要不要负刑事责任|需要承担.*责任)")
# 明显与刑事法律无关
RE_OFFTOPIC = re.compile(r"^(你好|hi|hello|在吗|你是谁|讲个笑话|天气|今天几号)[\s。！!?？]*$", re.I)


def _enforce_drafting_permission(state: GraphState, patch: Dict[str, Any]) -> Dict[str, Any]:
    """
    【RBAC 落地点】生成正式法律文书需要 WRITE 权限。

    为什么把权限判定放在路由这一层：
      文书是要对外出具、盖章、承担执业责任的产物，
      "谁能让系统出文书"是业务规则而非工具细节。放在路由处，
      降级决策会写进 route_reason / warnings，落进 timeline，可审计可回放；
      放到 draft 节点里再拦，则已经白跑了一次研判与 LLM 调用。

    降级而非报错：法务专员问"帮我出一份法律意见书"，
    给他一份研判结论（他有 READ 权限）比甩一个 403 有用得多，
    同时明确告知"正式文书需律师及以上角色出具"。
    """
    if patch.get("intent") != "drafting":
        return patch

    role = state.get("user_role") or None
    required = getattr(config, "RBAC_DRAFTING_PERMISSION", "WRITE")
    if rbac.check_permission(role, required):
        return patch

    label = rbac.ROLE_LABELS.get(role or "", "未登录")
    notice = (f"当前角色「{label}」无 {required} 权限，不能出具正式法律文书；"
              f"已自动降级为研判分析输出。如需文书，请联系管理员升级角色。")
    return {
        **patch,
        "intent": "analysis",
        "doc_type": None,
        "route_reason": (patch.get("route_reason", "") +
                         f" → RBAC 降级：{label} 缺少 {required} 权限，转为研判"),
        "warnings": (patch.get("warnings") or []) + [notice],
        "rbac_downgraded": True,
        "rbac_notice": notice,
    }


def _rule_route(q: str) -> Dict[str, Any] | None:
    """规则判定。返回 None 表示规则无法确定，需交给 LLM。"""
    if RE_OFFTOPIC.match(q.strip()):
        return {"intent": "unknown", "route_reason": "规则命中：与刑事法律无关的寒暄类输入",
                "query_type_hint": "general", "doc_type": None}

    doc_verb, doc_type = RE_DOC_VERB.search(q), RE_DOC_TYPE.search(q)
    if doc_verb and doc_type:
        return {"intent": "drafting",
                "route_reason": f"规则命中：出现文书动词「{doc_verb.group(1)}」+ 文种「{doc_type.group(1)}」",
                "query_type_hint": "scope" if RE_SCOPE.search(q) else "general",
                "doc_type": doc_type.group(1)}

    has_no, has_scope = RE_ARTICLE_NO.search(q), RE_SCOPE.search(q)
    # 只有条号/范围、且没有任何研判诉求 → 纯查条文
    if (has_no or has_scope) and not RE_ANALYSIS.search(q):
        return {"intent": "retrieval",
                "route_reason": ("规则命中：出现明确条号且无研判诉求"
                                 if has_no else "规则命中：出现编/章/节范围限定且无研判诉求"),
                "query_type_hint": "precise_article" if has_no else "scope",
                "doc_type": None}

    return None                       # 语义模糊，交给 LLM


@node("router")
def router_node(state: GraphState) -> Dict[str, Any]:
    q = state.get("user_query", "")

    # 空输入在 intake 已标记降级，这里直接透传，不做多余判断
    if state.get("degraded"):
        return {}

    hit = _rule_route(q)
    if hit:
        return _enforce_drafting_permission(state, hit)

    # ---- LLM 兜底判定 ----
    data, usage, err = call_llm_json(
        prompts.ROUTER_SYSTEM,
        prompts.build_router_user(state),
        tag="router",
        temperature=config.LLM_TEMPERATURE_ROUTER,
        max_tokens=config.LLM_MAX_TOKENS_ROUTER,
        required_keys=["intent"],
    )
    if err:
        # 路由失败不能阻断主链路：退回最保守的默认路径
        default = "analysis" if RE_ANALYSIS.search(q) else "retrieval"
        return {
            "intent": default,
            "route_reason": f"LLM 路由失败，按规则降级为 {default}",
            "query_type_hint": "general",
            "warnings": [f"router LLM 失败已降级：{err}"],
            "llm_failures": state.get("llm_failures", 0) + 1,
        }
    intent = data.get("intent")
    if intent not in ("retrieval", "analysis", "drafting", "unknown"):
        intent = "analysis"       # 非法枚举值时取最通用的研判链路，不阻断用户
    return _enforce_drafting_permission(state, {
        "intent": intent,
        "route_reason": f"LLM 判定：{data.get('route_reason', '')}",
        "query_type_hint": data.get("query_type_hint") or "general",
        "doc_type": data.get("doc_type") or state.get("doc_type"),
        **usage_patch(usage),
    })
