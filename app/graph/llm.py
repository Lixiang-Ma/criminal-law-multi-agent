# -*- coding: utf-8 -*-
"""
L2 · LLM 客户端封装（DeepSeek / OpenAI 兼容接口）

为什么不直接用 langchain 的 ChatOpenAI：
  1. 本项目对「重试语义」有特殊要求——参数类错误不重试、网络类错误指数退避，
     与 MCP 层的 retryable 语义保持一致，自己控更直接；
  2. 需要精确的 token 计量并累加进 State.cost，供企业成本核算；
  3. 少一层抽象，异常栈更清晰，法律系统排障时这点很重要。

三个关键能力：
  - chat_json()：强制结构化输出 + JSON 修复，Agent 节点的主力接口
  - stream()：真流式，供 L1 接入层做逐字推送
  - MOCK 模式：无密钥/无网时仍可跑通全图，用于验证拓扑与分支逻辑
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, Generator, List, Optional, Tuple

import config

logger = logging.getLogger("graph.llm")


class LLMError(Exception):
    """LLM 调用异常。retryable 决定 Agent 节点是退避重试还是直接走降级分支。"""

    def __init__(self, message: str, retryable: bool = True, code: str = "UPSTREAM_ERROR"):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.code = code


# ==========================================================================
# 客户端单例
# ==========================================================================
_client = None


def get_client():
    """懒加载 OpenAI 客户端。trust_env=False 时显式绕过系统代理（config 已有约定）。"""
    global _client
    if _client is not None:
        return _client
    try:
        import httpx
        from openai import OpenAI
    except ImportError as e:
        raise LLMError(f"缺少依赖: {e}，请先 pip install openai", retryable=False,
                       code="INTERNAL_ERROR")

    if not config.DEEPSEEK_API_KEY:
        raise LLMError("未配置 DEEPSEEK_API_KEY，请在 .env 中设置或启用 LLM_MOCK=1",
                       retryable=False, code="PERMISSION_DENIED")

    _client = OpenAI(
        api_key=config.DEEPSEEK_API_KEY,
        base_url=config.DEEPSEEK_BASE_URL,
        timeout=config.DEEPSEEK_TIMEOUT,
        http_client=httpx.Client(
            trust_env=config.DEEPSEEK_TRUST_ENV,
            timeout=config.DEEPSEEK_TIMEOUT,
        ),
    )
    return _client


# ==========================================================================
# 思考模式（reasoning）控制
# ==========================================================================
def thinking_enabled(thinking: Optional[bool], tag: str = "") -> bool:
    """
    判定本次调用是否启用思考。
    优先级：显式入参 > 按角色覆盖表 LLM_THINKING_BY_ROLE[tag] > 全局 LLM_THINKING。
    """
    if thinking is not None:
        return bool(thinking)
    by_role = getattr(config, "LLM_THINKING_BY_ROLE", None) or {}
    return bool(by_role.get(tag, getattr(config, "LLM_THINKING", True)))


def thinking_kwargs(thinking: Optional[bool] = None, tag: str = "") -> Dict[str, Any]:
    """
    关闭思考所需的请求参数。

    为什么必须显式关闭：本模型默认开启思考，而 reasoning_tokens 与正文【共用
    max_tokens 预算】且长度无上界——实测最坏一次吃满 8000 预算导致正文 0 字。
    已实测：{"thinking": {"type": "disabled"}} 有效；{"enable_thinking": False} 无效。
    """
    if thinking_enabled(thinking, tag):
        return {}
    return {"extra_body": {"thinking": {"type": "disabled"}}}


def _usage_of(resp: Any) -> Dict[str, int]:
    """提取 usage，并单独记录 reasoning_tokens——思考是否真的关掉，只能靠它验证。"""
    u = getattr(resp, "usage", None)
    r = getattr(getattr(u, "completion_tokens_details", None), "reasoning_tokens", 0) or 0
    return {
        "prompt_tokens": getattr(u, "prompt_tokens", 0) if u else 0,
        "completion_tokens": getattr(u, "completion_tokens", 0) if u else 0,
        "total_tokens": getattr(u, "total_tokens", 0) if u else 0,
        "reasoning_tokens": r,
    }


# ==========================================================================
# 核心调用
# ==========================================================================
def chat(
    system: str,
    user: str,
    temperature: float = None,
    max_tokens: int = None,
    json_mode: bool = False,
    tag: str = "",
    model: str = None,
    thinking: Optional[bool] = None,
) -> Tuple[str, Dict[str, int]]:
    """
    同步文本补全。返回 (文本, usage)。
    内部已做指数退避重试；超出重试次数抛 LLMError 由节点决定降级路径。
    """
    if config.LLM_MOCK:
        return _mock_response(system, user, tag), {"prompt_tokens": 0,
                                                   "completion_tokens": 0,
                                                   "total_tokens": 0}

    messages = [{"role": "system", "content": system},
                {"role": "user", "content": user}]
    kwargs: Dict[str, Any] = {
        "model": model or config.DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": config.LLM_TEMPERATURE if temperature is None else temperature,
        "max_tokens": config.LLM_MAX_TOKENS if max_tokens is None else max_tokens,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    kwargs.update(thinking_kwargs(thinking, tag))

    last_err = None
    for attempt in range(config.LLM_MAX_RETRIES):
        try:
            resp = get_client().chat.completions.create(**kwargs)
            choice = resp.choices[0]
            msg = choice.message
            text = (getattr(msg, "content", None) or "").strip()
            usage = _usage_of(resp)
            # 本应关闭思考却仍在思考 → 说明关闭参数失效或模型侧忽略，
            # 不报错但必须留痕：思考会挤占正文预算，是截断类故障的根源。
            if usage["reasoning_tokens"] and not thinking_enabled(thinking, tag):
                logger.warning(
                    "[%s] 已请求关闭思考，但模型仍消耗 %s reasoning tokens，"
                    "请检查 thinking 参数是否被上游网关忽略", tag or "llm",
                    usage["reasoning_tokens"],
                )
            if not text:
                # 区分「空内容」的几种真实成因，避免把审核拦截误当成瞬时抽风反复重试：
                #   · 内容安全策略拦截 —— DeepSeek 对触发审核的内容返回空 content
                #     且 finish_reason=sensitive，同一问法会稳定复现，重试无意义；
                #   · max_tokens 截断 —— 输出未起头就被截断，需调大上限；
                #   · 其余 —— 视为瞬时空响应，按原逻辑退避重试。
                finish_reason = getattr(choice, "finish_reason", None)
                is_filtered = finish_reason in ("sensitive", "safety", "content_filter")
                if not is_filtered:
                    mod = getattr(resp, "moderation", None) or getattr(choice, "moderation", None)
                    is_filtered = bool(mod)
                if is_filtered:
                    raise LLMError(
                        "内容被模型安全策略拦截（返回空内容），请调整表述后重试",
                        retryable=False, code="CONTENT_FILTERED",
                    )
                if finish_reason == "length":
                    raise LLMError(
                        f"模型输出被 max_tokens 截断（{(max_tokens or config.LLM_MAX_TOKENS)}）且未产出内容",
                        retryable=True,
                    )
                raise LLMError("模型返回空内容", retryable=True)
            return text, usage
        except LLMError as e:
            last_err = e
            if not e.retryable:
                raise
        except Exception as e:  # noqa: BLE001 — SDK 异常类型繁杂，统一归类判定
            last_err = e
            if not _is_retryable_exception(e):
                raise LLMError(f"LLM 调用失败（不可重试）: {e}", retryable=False)
        # 指数退避：1s → 2s → 4s
        if attempt < config.LLM_MAX_RETRIES - 1:
            time.sleep(config.LLM_RETRY_BASE_DELAY * (2 ** attempt))

    raise LLMError(f"LLM 调用重试 {config.LLM_MAX_RETRIES} 次仍失败: {last_err}",
                   retryable=True)


def chat_json(
    system: str,
    user: str,
    temperature: float = None,
    max_tokens: int = None,
    tag: str = "",
    required_keys: Optional[List[str]] = None,
    model: str = None,
    thinking: Optional[bool] = None,
) -> Tuple[Dict[str, Any], Dict[str, int]]:
    """
    结构化输出接口——Agent 节点的主力。

    三层保障：
      1. 请求侧开 json_object 模式，从源头约束格式；
      2. 解析失败走 JSON 修复（剥离代码块、截取最外层花括号、清理尾逗号）；
      3. 仍失败则重新请求一次并在 prompt 中显式纠正，再失败才抛错。
    """
    err_hint = ""
    for round_no in range(2):
        text, usage = chat(
            system, user + err_hint,
            temperature=temperature, max_tokens=max_tokens,
            json_mode=True, tag=tag, model=model, thinking=thinking,
        )
        data = parse_json(text)
        if data is not None:
            if required_keys:
                missing = [k for k in required_keys if k not in data]
                if missing and round_no == 0:
                    err_hint = (f"\n\n【格式纠正】上次输出缺少必需字段 {missing}，"
                                f"请重新输出包含全部字段的完整 JSON。")
                    continue
            return data, usage
        if round_no == 0:
            err_hint = ("\n\n【格式纠正】上次输出不是合法 JSON，"
                        "请只输出一个 JSON 对象，不要包裹代码块、不要附加说明文字。")

    raise LLMError(f"[{tag}] 模型连续两次未能输出合法 JSON", retryable=False,
                   code="UPSTREAM_ERROR")


def stream(
    system: str,
    user: str,
    temperature: float = None,
    max_tokens: int = None,
    model: str = None,
    thinking: Optional[bool] = None,
) -> Generator[str, None, None]:
    """真流式生成，逐 token yield。供 L1 接入层做 SSE 推送。"""
    if config.LLM_MOCK:
        for ch in _mock_response(system, user, "stream"):
            time.sleep(0.002)
            yield ch
        return

    try:
        resp = get_client().chat.completions.create(
            model=model or config.DEEPSEEK_MODEL,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            temperature=config.LLM_TEMPERATURE if temperature is None else temperature,
            max_tokens=config.LLM_MAX_TOKENS if max_tokens is None else max_tokens,
            stream=True,
            **thinking_kwargs(thinking),
        )
        for chunk in resp:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            piece = getattr(delta, "content", None)
            if piece:
                yield piece
    except Exception as e:  # noqa: BLE001
        raise LLMError(f"流式调用失败: {e}", retryable=_is_retryable_exception(e))


# ==========================================================================
# JSON 修复
# ==========================================================================
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def parse_json(text: str) -> Optional[Dict[str, Any]]:
    """
    尽最大努力把模型输出解析成 dict。失败返回 None（由调用方决定重试或降级）。
    实测最常见的坏格式：``` 包裹、前后带解释文字、对象末尾多余逗号，
    以及 max_tokens 截断导致的不闭合 JSON（flash 类模型高频）。
    """
    if not text:
        return None
    candidates = [text.strip()]

    if config.LLM_JSON_REPAIR:
        m = _FENCE_RE.search(text)
        if m:
            candidates.append(m.group(1).strip())
        # 截取最外层花括号
        i, j = text.find("{"), text.rfind("}")
        if i != -1 and j > i:
            candidates.append(text[i:j + 1])
        # 截取最外层方括号（模型偶发返回 JSON 数组而非对象）
        ai, aj = text.find("["), text.rfind("]")
        if ai != -1 and aj > ai:
            candidates.append(text[ai:aj + 1])

    seen = set()
    for c in candidates:
        if c in seen:
            continue
        seen.add(c)
        # 1) 直接解析 + 去尾逗号
        for variant in (c, _TRAILING_COMMA_RE.sub(r"\1", c)):
            data = _try_load(variant)
            if data is not None:
                return data
        # 2) 括号不闭合 / 被截断修复（仅在确有未闭合括号时尝试，避免误修）
        repaired = _repair_truncated_json(c)
        if repaired is not None:
            return repaired
    return None


def _try_load(s: str) -> Optional[Dict[str, Any]]:
    """严格解析为 dict（或首元素为 dict 的 list），失败返回 None。"""
    try:
        data = json.loads(s)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(data, dict):
        return data
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0]
    return None


def _repair_truncated_json(s: str) -> Optional[Dict[str, Any]]:
    """
    修复因 max_tokens 截断 / 括号不闭合而无效的 JSON。

    仅在扫描发现确有未闭合括号（stack 非空）时才尝试修复，
    避免对"本就合法或彻底无关"的文本误修。
    策略：先补未闭合字符串（若停在字符串内），再逆序补未闭合括号；
    仍失败时逐字符回退尾部重建结构（处理停在中途字符串/值的情况）。
    """
    s = s.strip()
    if not s:
        return None
    openers = {"{": "}", "[": "]"}
    closers = {"}": "{", "]": "["}
    stack: List[str] = []
    in_str = False
    esc = False
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch in openers:
            stack.append(openers[ch])
        elif ch in closers:
            if stack and stack[-1] == ch:
                stack.pop()
    if not stack:
        # 括号本就平衡 —— 不是截断问题，不强行修复（避免误判）
        return None

    def _close(base: str) -> Optional[Dict[str, Any]]:
        r = base
        if in_str:
            r += '"'
        r += "".join(reversed(stack))
        return _try_load(r)

    data = _close(s)
    if data is not None:
        return data
    # 逐字符回退尾部，重建结构后再补括号（处理尾部残缺值/字符串）
    for cut in range(1, min(len(s), 96)):
        trimmed = s[:-cut]
        if not trimmed:
            break
        t_in_str = trimmed.count('"') % 2 == 1
        r = trimmed
        if t_in_str:
            r += '"'
        r += "".join(reversed(stack))
        data = _try_load(r)
        if data is not None:
            return data
    return None


_RETRYABLE_KEYWORDS = (
    "timeout", "timed out", "connection", "connect", "network", "temporarily",
    "rate limit", "429", "500", "502", "503", "504", "overloaded", "ssl",
)


def _is_retryable_exception(e: Exception) -> bool:
    """
    按异常文本判定可重试性。
    刻意不用 isinstance 匹配 openai 的具体异常类——SDK 大版本间类名变动频繁，
    字符串判定虽粗糙但更稳定，且判错的代价只是多重试一次。
    """
    s = f"{type(e).__name__} {e}".lower()
    if "authentication" in s or "api key" in s or "invalid_request" in s:
        return False
    return any(k in s for k in _RETRYABLE_KEYWORDS)


# ==========================================================================
# MOCK 模式：无密钥/无网时验证图拓扑
# ==========================================================================
def _mock_response(system: str, user: str, tag: str) -> str:
    """
    按 tag 返回结构合法的假响应。
    价值在于：能在零成本、零延迟下验证"节点流转、条件分支、回环、降级"是否正确，
    这些恰恰是 Graph 编排最容易写错、也最难靠真实调用调试的部分。
    """
    ids = re.findall(r"id=(art_\d+)", user)
    refs = re.findall(r"id=art_\d+ \| (第[\u4e00-\u9fa5]+条)", user)
    first_id = ids[0] if ids else "art_0"
    first_ref = refs[0] if refs else "第一条"

    if tag == "router":
        return json.dumps({
            "intent": "analysis", "route_reason": "[MOCK] 默认按研判处理",
            "query_type_hint": "general", "doc_type": None}, ensure_ascii=False)

    if tag == "retrieval":
        return json.dumps({
            "rewritten_query": (user.split("【本轮用户输入】")[-1].strip()[:60]
                                if "【本轮用户输入】" in user else user[:60]),
            "tool": "law.search_articles", "params": {}, "reason": "[MOCK] 默认混合检索",
        }, ensure_ascii=False)

    if tag == "rewrite":
        # 多轮改写：把【本轮追问】后面那段抽出来当改写结果即可，保持可复现。
        tail = user.split("【本轮追问】")[-1].strip() if "【本轮追问】" in user else user
        tail = tail.split("请输出")[0].strip()  # 去掉 MOCK 中的指令后缀，保持 query 干净
        return json.dumps({
            "rewritten_query": tail[:80],
        }, ensure_ascii=False)

    if tag == "analysis":
        # LLM_MOCK_HIGH_RISK=1 时把风险等级抬到 high，用于端到端验证 HITL
        # 中断→复核→resume 闭环（mock 默认 medium 不会触发人工复核）。
        # 该开关仅影响 mock，真实链路行为不受任何影响。
        risk_level = "high" if os.getenv("LLM_MOCK_HIGH_RISK", "0") == "1" else "medium"
        return json.dumps({
            "fact_summary": "[MOCK] 事实梳理",
            "candidate_charges": [{
                "charge": "[MOCK]候选罪名", "article_id": first_id, "article_ref": first_ref,
                "elements": {"主体": "满足", "主观方面": "事实不明",
                             "客体": "满足", "客观方面": "满足"},
                "conclusion": "依现有信息无法认定", "reasoning": "[MOCK] 主观方面事实不足"}],
            "legal_basis": [{"article_id": first_id, "article_ref": first_ref,
                             "point": "[MOCK] 提供定性依据"}],
            "sentencing_reference": "[MOCK] 详见法条原文",
            "compliance_advice": ["[MOCK] 固定证据", "[MOCK] 内部自查", "[MOCK] 咨询律师"],
            "uncertainties": ["[MOCK] 主观故意的证据材料缺失"],
            "risk_level": risk_level, "risk_reason": "[MOCK] 高风险，需人工复核",
        }, ensure_ascii=False)

    if tag == "draft":
        return json.dumps({
            "title": "[MOCK] 法律意见书",
            "sections": [{"heading": "一、事实概述", "content": "[MOCK] 事实"},
                         {"heading": "二、法律分析", "content": f"[MOCK] 参见{first_ref}"},
                         {"heading": "三、处置建议", "content": "[MOCK] 建议"}],
            "citations": [{"article_id": first_id, "article_ref": first_ref,
                           "point": "[MOCK] 定性依据"}],
            "risk_statement": "[MOCK] 中等风险",
            "reserved_matters": ["[MOCK] 事实待补充"],
        }, ensure_ascii=False)

    if tag == "validation":
        return json.dumps({
            "passed": True, "score": 92,
            "checked": ["C1", "C2", "C3", "C4", "C5", "C6", "C7"],
            "issues": [], "verdict": "[MOCK] 引用真实、结论审慎，通过",
        }, ensure_ascii=False)

    return "[MOCK] 无匹配标签的默认响应"
