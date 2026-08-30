# -*- coding: utf-8 -*-
"""
可观测性 · 请求级审计

目标（对应要求 2）：对每一次请求记录一条结构化审计日志，覆盖排查与效果分析所需的全部关键信息：
  · 用户问题（脱敏）
  · query 改写结果
  · 检索召回列表（条号 + 得分）
  · Agent 流转路径
  · 各节点耗时
  · 最终输出（脱敏）
  · 校验 / 风险 / 降级 / 成本等元数据

实现：
  - 一条请求 = 一条 JSON 行，写入 logs/requests.jsonl（按大小滚动）。
  - 同时打一条 INFO 级日志（经 logging 底座，带 trace_id），便于实时观测。
  - 隐私数据默认脱敏（config.PII_REDACT_ENABLED / OBS_MASK_FINAL_ANSWER），
    保证隐私不进日志/审计文件——这是安全合规的硬要求。

对外 API：
  build_request_record(state) -> dict        # 纯构造，便于单测
  log_request(state)         -> None         # 写日志 + 写审计文件（runner 在收口时调用）
"""
from __future__ import annotations

import json
import os
import time

import config
from app.observability.logging import get_logger
from app.security import sanitize

_logger = get_logger("observability.trace")

# 审计文件滚动：保留最近 3 个历史文件
_MAX_HISTORY = 3


def build_request_record(state: dict) -> dict:
    """从最终 State 汇总一条请求审计记录。所有隐私字段在此处脱敏。"""
    redact = config.PII_REDACT_ENABLED
    tl = state.get("timeline") or []
    cost = state.get("cost") or {}
    rep = state.get("validation_report") or {}

    # ---------- 检索召回列表（条号 + 得分 + 是否上下文） ----------
    retrieval = []
    for a in (state.get("retrieved_articles") or []):
        if not isinstance(a, dict):
            continue
        retrieval.append({
            "doc_type": a.get("doc_type") or "法条",
            "article_id": a.get("article_id"),
            "case_id": a.get("case_id"),
            "article_ref": a.get("article_ref"),
            "score": a.get("score"),
            "is_context": bool(a.get("_is_context")),
        })

    # ---------- 最终输出脱敏 ----------
    final_answer = state.get("final_answer") or ""
    if config.OBS_MASK_FINAL_ANSWER and final_answer:
        final_answer = sanitize.sanitize_for_log(
            final_answer, max_preview=config.MCP_LOG_PARAM_PREVIEW, enabled=redact
        )

    return {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "trace_id": state.get("trace_id"),
        "session_id": state.get("session_id"),
        "tenant_id": state.get("tenant_id"),
        "user_id": state.get("user_id"),
        "user_role": state.get("user_role"),
        "scenario": state.get("scenario"),
        "intent": state.get("intent"),
        "doc_type": state.get("doc_type"),
        # 隐私字段脱敏后记录
        "user_query": sanitize.sanitize_for_log(
            state.get("user_query", ""), max_preview=config.PII_MAX_PREVIEW, enabled=redact),
        "rewritten_query": sanitize.sanitize_for_log(
            state.get("rewritten_query") or "", max_preview=config.PII_MAX_PREVIEW, enabled=redact),
        "retrieval": retrieval,
        "retrieval_confidence": state.get("retrieval_confidence"),
        "path": " → ".join(t.get("node", "?") for t in tl),
        "node_latency": {t.get("node"): t.get("latency_ms") for t in tl},
        "cost": {
            "llm_calls": cost.get("llm_calls", 0),
            "tool_calls": cost.get("tool_calls", 0),
            "total_tokens": cost.get("total_tokens", 0),
            "latency_ms": cost.get("latency_ms", 0),
        },
        "validation": {
            "passed": state.get("validation_passed"),
            "score": rep.get("score"),
            "issues": len(rep.get("issues") or []),
        },
        "risk_level": state.get("risk_level"),
        "citation_count": len(state.get("citations") or []),
        "degraded": state.get("degraded"),
        "degrade_reason": state.get("degrade_reason"),
        "need_human_review": state.get("need_human_review"),
        "error_count": len(state.get("errors") or []),
        "warning_count": len(state.get("warnings") or []),
        "final_answer": final_answer,
    }


def _rotate_if_needed(path: str) -> None:
    """按大小滚动审计文件，保留最近 _MAX_HISTORY 个历史。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    limit = config.OBS_LOG_ROTATE_MB * 1024 * 1024
    if size < limit:
        return
    # requests.jsonl -> requests.jsonl.1 -> .2 -> .3（最旧丢弃）
    for i in range(_MAX_HISTORY, 0, -1):
        old = f"{path}.{i}"
        prev = f"{path}.{i - 1}" if i > 1 else path
        if os.path.exists(prev):
            try:
                if os.path.exists(old):
                    os.remove(old)
                os.rename(prev, old)
            except OSError:
                pass


def log_request(state: dict) -> None:
    """收口时调用：写一条结构化审计记录。任何异常都不应影响主流程。"""
    if not config.OBSERVABILITY_ENABLED:
        return
    try:
        record = build_request_record(state)
        # 实时 INFO 日志（带 trace_id，便于按 tid 串联）
        _logger.info("request done | path=%s | risk=%s | citations=%d | degraded=%s",
                     record["path"], record["risk_level"], record["citation_count"],
                     record["degraded"])
        # 落审计文件（JSON 行）
        out_dir = config.resolve_path(config.OBS_LOG_DIR)
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, config.OBS_LOG_FILE)
        _rotate_if_needed(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001 — 审计失败绝不允许拖垮主请求
        try:
            _logger.warning("audit log failed: %s", e)
        except Exception:  # noqa: BLE001
            pass
