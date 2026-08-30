# -*- coding: utf-8 -*-
"""
L2 · 节点公共基座

把「耗时埋点、异常捕获、降级标记、错误累加」这些横切关注点收敛到一个装饰器，
节点函数里只写业务逻辑。与阶段 2 的 MCP 工具装饰器是同一套思路：
    横切能力集中一处实现，业务代码保持干净，改一次全局生效。

关键约定：**节点函数永不抛异常**。
任何未捕获异常都会被装饰器转成"错误记录 + 降级标记"写进 State，
让 Graph 能继续走到 fallback 节点给用户一个交代，
而不是整个请求 500。法律系统里"没有回答"比"崩溃"体面得多。

唯一例外：LangGraph 的**控制流异常**（GraphBubbleUp 家族，含 interrupt() 抛出的
GraphInterrupt、Command 转发用的 ParentCommand）必须原样上抛。
它们不是"错误"，而是引擎用来暂停/跳转的机制 —— 一旦被这里的兜底 except 吞掉，
HITL 的 interrupt() 就会退化成"记一条错误日志然后继续跑"，人工复核永远触发不了。
"""
from __future__ import annotations

import functools
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.graph.state import GraphState, make_error, make_timing
from app.observability.logging import get_logger

_logger = get_logger("graph.node")

try:
    # GraphBubbleUp 是 GraphInterrupt / ParentCommand / GraphDelegate 的共同基类
    from langgraph.errors import GraphBubbleUp as _ControlFlowSignal
except ImportError:  # 极老版本或未安装 langgraph（单测桩场景）
    class _ControlFlowSignal(Exception):  # type: ignore[no-redef]
        """占位：无 langgraph 时不会有控制流异常，捕获它等于不生效。"""


def node(name: str, critical: bool = False) -> Callable:
    """
    节点装饰器。

    critical=True 表示该节点失败会导致无法继续（如检索），
    装饰器会置 degraded=True 并写明原因，由条件分支路由到 fallback。
    critical=False 表示可容错跳过（如文书生成失败仍可返回研判结论）。
    """

    def deco(fn: Callable[[GraphState], Dict[str, Any]]) -> Callable:
        @functools.wraps(fn)
        def wrapper(state: GraphState) -> Dict[str, Any]:
            started = time.perf_counter()
            try:
                out = fn(state) or {}
                out.setdefault("timeline", []).append(
                    make_timing(name, started, "ok", **_digest(name, out))
                )
                return out
            except _ControlFlowSignal:
                # interrupt() / Command 转发：这是引擎的暂停信号，不是故障。
                # 必须原样上抛，交给 Pregel 保存检查点并把中断信息返回给调用方。
                raise
            except Exception as e:  # noqa: BLE001 — 节点级兜底，必须捕获一切
                code = getattr(e, "code", "INTERNAL_ERROR")
                # 节点异常不再静默：写结构化日志带 trace_id，排障时可按 trace 串联全链路
                _logger.error("节点 %s 抛异常（critical=%s）: %s", name, critical, e, exc_info=True)
                patch: Dict[str, Any] = {
                    "errors": [make_error(name, code, str(e))],
                    "timeline": [make_timing(name, started, "error", error=code)],
                }
                if critical:
                    patch["degraded"] = True
                    patch["degrade_reason"] = f"{name} 节点失败：{str(e)[:120]}"
                else:
                    patch["warnings"] = [f"{name} 节点失败但可跳过：{str(e)[:120]}"]
                return patch

        return wrapper

    return deco


def _digest(name: str, out: Dict[str, Any]) -> Dict[str, Any]:
    """给耗时记录补一点业务摘要，让 timeline 直接可读，排障时不用再翻 State。"""
    d: Dict[str, Any] = {}
    if "retrieved_articles" in out:
        d["articles"] = len([a for a in (out["retrieved_articles"] or []) if a.get("doc_type") != "判例"])
    if "intent" in out:
        d["intent"] = out["intent"]
    if "risk_level" in out and out["risk_level"]:
        d["risk"] = out["risk_level"]
    if "validation_passed" in out:
        d["passed"] = out["validation_passed"]
        rep = out.get("validation_report") or {}
        if rep:
            d["score"] = rep.get("score")
    return d


def usage_patch(usage: Dict[str, int], llm_calls: int = None, tool_calls: int = 0) -> Dict:
    """构造 cost 增量补丁，交给 merge_cost reducer 累加。

    llm_calls 优先级：显式参数 > usage.get("llm_calls") > 1。
    让 merge_usage 产出的调用次数能透传到 cost，避免多调用节点（如控辩对抗三段）
    的 llm_calls 被默认值 1 吞掉。
    """
    if llm_calls is None:
        llm_calls = (usage.get("llm_calls", 1) if usage else 1)
    return {
        "cost": {
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
            "llm_calls": llm_calls,
            "tool_calls": tool_calls,
        }
    }


def merge_usage(*usages: Optional[Dict[str, int]]) -> Dict[str, int]:
    """
    合并多次 LLM 调用的 token 用量，统一替代各 agent 里散落的 _merge_usage / _sum_usage。

    None / 空字典自动跳过；返回值含 llm_calls（按非空 usage 个数计数），
    可被 usage_patch 直接透传到 cost.llm_calls。
    """
    tot: Dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    n = 0
    for u in usages:
        if not u:
            continue
        tot["prompt_tokens"] += u.get("prompt_tokens", 0)
        tot["completion_tokens"] += u.get("completion_tokens", 0)
        tot["total_tokens"] += u.get("total_tokens", 0)
        n += 1
    tot["llm_calls"] = n
    return tot


def call_llm_json(
    system: str,
    user: str,
    *,
    tag: str,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    required_keys: Optional[List[str]] = None,
    model: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, int], Optional[str]]:
    """
    统一封装 llm.chat_json + LLMError 捕获，消除各 agent 重复的 try/except 样板。

    返回三元组 (data, usage, error)：
      · 成功：data=dict, usage=dict, error=None
      · 失败：data=None, usage={}, error=失败原因（str）

    调用方据 error 自行决定降级策略（规则兜底 / 转人工复核 / 跳过该段），
    因为各 agent 的降级语义不同——本函数只收敛“调用+捕获”，不越权决定降级。
    """
    from app.graph import llm  # 延迟 import，避免 base ↔ llm 循环引用
    try:
        data, usage = llm.chat_json(
            system, user,
            temperature=temperature, max_tokens=max_tokens,
            tag=tag, required_keys=required_keys, model=model,
        )
        return data, usage, None
    except llm.LLMError as e:
        return None, {}, str(e)
