# -*- coding: utf-8 -*-
"""
L2 · validate 节点 —— 合规校验 Agent（系统内唯一有否决权的角色）

【双闸门设计】
  闸门 A · 程序化校验（确定性、零成本、不可绕过）
      C1 引用真实性：正文出现的每个条号是否真在召回集中
      C2 引文一致性：引号内的条文引述是否与原文一致
      C5 绝对化表述：正则扫描禁用措辞
      C7 免责声明：是否齐备
  闸门 B · LLM 语义校验（判断代码判不了的事）
      C3 结论与依据是否真的匹配（"挂羊头卖狗肉"式引用）
      C4 越权断言（凭空出现的数额标准、刑期预测、司法解释）
      C6 存疑事项是否被含糊带过

【为什么必须两道而不是一道】
  只有 LLM：引用真伪这种确定性问题交给概率模型，会出现"漏判"，
           且模型校验自己的输出存在同源偏差。
  只有程序：无法判断"引用了正确的条，但结论跟这条根本不搭"。
两者是互补关系。最终判定取【两者的交集】——任一闸门否决即不通过，
宁可多回环一次，也不让幻觉流向用户。

【降级安全方向】
LLM 校验失败时，不是"默认通过"而是"程序化结论 + 强制人工复核标记"。
校验环节的降级必须朝安全侧倒，这是法律系统与普通系统的根本区别。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

import config
from app.graph import citations, prompts, tools
from app.graph.agents.base import call_llm_json, node, usage_patch
from app.graph.state import GraphState

# 条号正则与合法条号基线一律取自 app.graph.citations
# —— 与 analyze 节点的出口清洗共用【同一口径】，
#    避免"analyze 判已剔除、validate 判编造"的口径漂移（本模块不再自带正则）。

# 绝对化表述黑名单
RE_ABSOLUTE = re.compile(r"(肯定构成|必然构成|必将|一定会被判|毫无疑问|百分之百|绝对构成|必定判处)")
# 无法溯源的经验性表述
RE_UNSOURCED = re.compile(r"(根据司法实践|司法实践中通常|一般来说会判|通常判处|据我了解|众所周知)")

_PENALTY = {"fatal": 50, "major": 20, "minor": 5}


def _flatten_analysis(ana: Dict[str, Any]) -> str:
    """
    把研判结论摊平成【自然语言文本】，供程序化校验扫描。

    【为什么不能直接 json.dumps —— 实测踩过的坑】
    C2 引文一致性靠"引号内的长字串"识别对法条原文的直接引述。
    而 JSON 序列化会给每一个字段值都套上双引号，于是
        "reasoning": "主观方面的证据材料不足以认定"
    这种普通结论文字，会被当成"引自法条的原文"去和法条正文逐字比对，
    结果必然对不上 → 判为 fatal → 校验永远不通过。
    实测表现是：任何一次正常研判都会被判 50 分不通过，白白触发一轮回环后转人工。
    校验器自身的误杀比不校验更糟，因为它会让所有真实问题淹没在噪声里。
    """
    parts: List[str] = [str(ana.get("fact_summary") or "")]
    for c in ana.get("candidate_charges") or []:
        if not isinstance(c, dict):
            continue
        parts.append(f"{c.get('charge', '')} {c.get('article_ref', '')} "
                     f"{c.get('conclusion', '')} {c.get('reasoning', '')}")
        for k, v in (c.get("elements") or {}).items():
            parts.append(f"{k}：{v}")
    for b in ana.get("legal_basis") or []:
        if isinstance(b, dict):
            parts.append(f"{b.get('article_ref', '')} {b.get('point', '')}")
    parts.append(str(ana.get("sentencing_reference") or ""))
    parts.extend(str(x) for x in (ana.get("compliance_advice") or []))
    parts.extend(str(x) for x in (ana.get("uncertainties") or []))
    parts.append(str(ana.get("risk_reason") or ""))
    return "\n".join(p for p in parts if p)


def _target_text(state: GraphState) -> Tuple[str, str]:
    """
    取待校验对象的纯文本形态。文书优先，其次研判结论。

    【防御】content 可能是非字符串（脏 checkpoint / mock 数据），
    直接交给 re.findall 会抛 TypeError 并被节点装饰器静默吞掉，
    表现为"校验莫名其妙没跑"。这里统一收敛成字符串。
    """
    doc = state.get("document")
    if isinstance(doc, dict):
        content = doc.get("content")
        if isinstance(content, str) and content:
            return content, "法律文书"
        return _flatten_document(doc), "法律文书"
    ana = state.get("analysis")
    return (_flatten_analysis(ana) if ana else ""), "研判结论"


def _flatten_document(doc: Dict[str, Any]) -> str:
    """文书对象摊平（content 缺失时的兜底），同样避免 JSON 引号污染。"""
    parts = [str(doc.get("title") or "")]
    for s in doc.get("sections") or []:
        if isinstance(s, dict):
            parts.append(f"{s.get('heading', '')}\n{s.get('content', '')}")
    parts.append(str(doc.get("risk_statement") or ""))
    parts.extend(str(x) for x in (doc.get("reserved_matters") or []))
    return "\n".join(p for p in parts if p)


def _program_check(state: GraphState) -> List[Dict[str, Any]]:
    """闸门 A：确定性校验，不依赖 LLM。"""
    text, kind = _target_text(state)
    articles = state.get("retrieved_articles") or []
    issues: List[Dict[str, Any]] = []
    if not text:
        return [{"level": "fatal", "check": "C0", "location": "整体",
                 "problem": "待校验内容为空", "evidence": "analysis 与 document 均为空",
                 "suggestion": "重新执行研判节点"}]

    # ---- C1 引用真实性 ----
    known_nos = citations.known_article_numbers(articles)
    fake_nos = sorted(citations.extract_cited_numbers(text) - known_nos)
    if fake_nos:
        # 文案用 format_article_nos 渲染：直接把 list 塞进 f-string 会显示成「第[201]条」
        nos_text = citations.format_article_nos(fake_nos)
        issues.append({
            "level": "fatal", "check": "C1", "location": f"{kind}正文",
            "problem": f"引用了本轮召回集中不存在的法条：{nos_text}",
            "evidence": f"本轮召回条号为 {citations.format_article_nos(known_nos)}",
            "suggestion": f"删除对{nos_text}的全部引用及其支撑的结论",
        })

    # ---- C2 引文一致性 ----
    # 【为什么不能只看"整串是否逐字命中"】
    # 引号在中文法律文书里大量用于强调术语、标注分歧点、括注行为描述，
    # 并不都是引述条文原文。按"整串不命中即 fatal"审判，会把模型自述一律判成
    # "引述与原文不一致"，几乎所有正常文书都被判 50 分不通过（线上已复现）。
    # 因此改为：先用 n-gram 重合度判断这段究竟【是不是在引述】，再分级。
    # 语料含法条 + 判例（corpus_text 拼接而非 or 短路，否则裁判主文永远比对不上）。
    corpus = citations.corpus_text(articles)
    if not citations.flat_text(corpus):
        issues.append({
            "level": "minor", "check": "C2", "location": "引述",
            "problem": "本轮无召回语料，引文一致性无法核验",
            "evidence": "retrieved_articles 为空或不含正文",
            "suggestion": "确认检索节点是否正常返回法条/判例原文",
        })
    else:
        quote_issues: List[Dict[str, Any]] = []
        for quote in re.findall(r"[“\"]([^”\"]{12,120})[”\"]", text):
            kind, ratio = citations.classify_quote(quote, corpus)
            # exact（逐字照录）与 free（模型自述 / 术语强调）都不构成问题
            if kind in ("free", "exact"):
                continue
            if kind == "altered":
                level, problem, sugg = (
                    "fatal",
                    "引述与召回原文高度相似但存在改动",
                    "逐字照录原文；尤其核对刑期、罚金数额、构成要件等关键表述",
                )
            elif kind == "ellipsis":
                level, problem, sugg = (
                    "major",
                    "省略式引用（含……），无法确认省略部分是否准确",
                    "补全原文，或确认省略部分未改变条文含义",
                )
            elif kind == "fabricated":
                level, problem, sugg = (
                    "major",
                    "引述自称条文内容，但召回语料中无对应原文（疑似编造或改写）",
                    "删除该引述，或改为引用本轮召回依据中确有记载的原文",
                )
            elif kind == "partial" and citations.has_legal_style(quote):
                # 部分像原文、又自称在写法定刑/数额档 —— 改条文内容是最危险的一类失真
                level, problem, sugg = (
                    "fatal",
                    "引述疑似改动了法条的刑期 / 数额等关键内容",
                    "逐字照录原文，禁止改动法定刑幅度与数额标准",
                )
            else:                       # partial 且不含条文措辞
                level, problem, sugg = (
                    "major",
                    "引述与召回原文部分重合，疑似改写",
                    "核对是否为省略式引用；若属改动原文，请逐字照录",
                )
            quote_issues.append({
                "level": level, "check": "C2",
                "location": f"引述「{quote[:24]}…」",
                "problem": problem,
                "evidence": f"与召回语料的 {citations.QUOTE_NGRAM} 字片段重合度为 {ratio:.0%}",
                "suggestion": sugg,
            })
        if quote_issues:
            # 只报最严重的一处，避免刷屏；但要保证报的是最严重的，不是碰巧第一个
            quote_issues.sort(key=lambda x: _PENALTY.get(x["level"], 0), reverse=True)
            issues.append(quote_issues[0])

    # ---- C5 绝对化表述 ----
    for m in RE_ABSOLUTE.finditer(text):
        issues.append({
            "level": "minor", "check": "C5", "location": f"「{m.group(1)}」",
            "problem": "使用了绝对化表述", "evidence": m.group(1),
            "suggestion": f"改为「可能构成」「存在被认定为…的风险」等留有余地的表述",
        })
        break
    for m in RE_UNSOURCED.finditer(text):
        issues.append({
            "level": "major", "check": "C4", "location": f"「{m.group(1)}」",
            "problem": "出现无法溯源的经验性表述", "evidence": m.group(1),
            "suggestion": "删除该表述，或改为明确标注为'本次法条依据未涵盖'",
        })
        break

    # ---- C7 免责声明 ----
    if state.get("document") and config.LEGAL_DISCLAIMER[:12] not in text:
        issues.append({
            "level": "minor", "check": "C7", "location": "文末",
            "problem": "缺少免责声明", "evidence": "正文未包含标准免责声明",
            "suggestion": "在文末追加标准免责声明",
        })

    # ---- 依据为空 ----
    ana = state.get("analysis") or {}
    if not (ana.get("legal_basis") or []):
        issues.append({
            "level": "major", "check": "C3", "location": "法律依据",
            "problem": "研判结论未绑定任何有效法条依据",
            "evidence": "legal_basis 为空",
            "suggestion": "补充法条依据，或将结论整体改为'依现有信息无法认定'",
        })
    return issues


def _score(issues: List[Dict[str, Any]]) -> Tuple[int, bool]:
    """按级别扣分。fatal / major 存在时一律不通过，不看分数。"""
    score = 100
    for i in issues:
        score -= _PENALTY.get(i.get("level", "minor"), 5)
    score = max(0, score)
    has_block = any(i.get("level") in ("fatal", "major") for i in issues)
    return score, (not has_block and score >= config.VALIDATION_PASS_SCORE)


@node("validate")
def validate_node(state: GraphState) -> Dict[str, Any]:
    # ---------- 闸门 A ----------
    issues = _program_check(state)
    warnings: List[str] = []
    checked = ["C1", "C2", "C5", "C7"]
    usage: Dict[str, int] = {}
    llm_calls = 0

    # 程序化已发现致命问题时，跳过 LLM 校验——结论不会改变，省一次调用
    fatal_early = any(i["level"] == "fatal" for i in issues)

    # ---------- 闸门 B ----------
    if not fatal_early:
        data, usage, err = call_llm_json(
            prompts.VALIDATION_SYSTEM,
            prompts.build_validation_user(state),
            tag="validation",
            temperature=config.LLM_TEMPERATURE_VALIDATE,
            max_tokens=config.LLM_MAX_TOKENS_VALIDATE,
            required_keys=["passed"],
        )
        if err:
            # 【安全侧降级】不默认通过，而是保留程序化结论并强制人工复核
            warnings.append(f"LLM 语义校验失败，仅保留程序化校验结论并转人工复核：{err}")
            verdict = "LLM 校验不可用，本结果仅经程序化校验，需人工复核"
            score, passed = _score(issues)
            report = {"passed": passed, "score": score, "checked": checked,
                      "issues": issues, "verdict": verdict, "llm_available": False}
            return {
                "validation_report": report,
                "validation_passed": passed,
                "need_human_review": True,
                "warnings": warnings,
                "llm_failures": state.get("llm_failures", 0) + 1,
            }
        llm_calls = 1
        checked = sorted(set(checked) | set(data.get("checked") or []) |
                         {"C3", "C4", "C6"})
        for i in (data.get("issues") or []):
            if isinstance(i, dict) and i.get("problem"):
                i.setdefault("level", "minor")
                i["source"] = "llm"
                issues.append(i)
        verdict = data.get("verdict", "")
    else:
        verdict = "程序化校验发现致命问题（引用不实），直接判定不通过"

    score, passed = _score(issues)
    report = {
        "passed": passed, "score": score, "checked": checked,
        "issues": issues, "verdict": verdict, "llm_available": llm_calls > 0,
        "gate": {"program_issues": sum(1 for i in issues if i.get("source") != "llm"),
                 "llm_issues": sum(1 for i in issues if i.get("source") == "llm")},
    }

    patch: Dict[str, Any] = {
        "validation_report": report,
        "validation_passed": passed,
        **usage_patch(usage, llm_calls=llm_calls),
    }
    # 校验反复不通过 → 已达重试上限时必须转人工，不能无限回环
    if not passed and state.get("validation_retry", 0) >= config.VALIDATION_MAX_RETRY:
        patch["need_human_review"] = True
        warnings.append("校验回环已达上限仍未通过，已标记需人工复核")
    if warnings:
        patch["warnings"] = warnings
    return patch
