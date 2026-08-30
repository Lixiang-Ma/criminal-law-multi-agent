# -*- coding: utf-8 -*-
"""
L3 · 统一返回信封与错误码体系

所有 MCP 工具【无论成功失败都返回同一结构】，上层 Agent 只需判断 ok 字段，
无需为每个工具写差异化的解析逻辑，也不必用 try/except 捕获跨进程异常。

    {
      "ok": true,
      "data": { ... },              # 成功时的业务数据；失败时为 null
      "error": {                    # 成功时为 null
        "code": "INVALID_PARAM",
        "message": "人类可读描述",
        "details": {...},
        "retryable": false          # 【关键】告诉 LangGraph 该不该重试
      },
      "meta": {
        "tool": "law.search_articles", "version": "1.0.0",
        "trace_id": "...", "latency_ms": 128, "ts": "2026-08-07T15:40:00Z"
      }
    }

retryable 字段是给 LangGraph 重试策略用的判定依据：
  可重试（TIMEOUT/UPSTREAM_ERROR/RATE_LIMITED）→ 指数退避后重试；
  不可重试（INVALID_PARAM/NOT_FOUND/PERMISSION_DENIED）→ 立即走条件分支，避免无效重试。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

import config


class ErrorCode:
    INVALID_PARAM = "INVALID_PARAM"          # 入参不合法（缺失、类型错、越界、枚举不匹配）
    NOT_FOUND = "NOT_FOUND"                  # 条号/章节不存在，或过滤后无命中
    TIMEOUT = "TIMEOUT"                      # 超过工具超时阈值
    UPSTREAM_ERROR = "UPSTREAM_ERROR"        # 依赖故障：Chroma、模型加载、磁盘等
    PERMISSION_DENIED = "PERMISSION_DENIED"  # 权限不足（RBAC）
    RATE_LIMITED = "RATE_LIMITED"            # 触发限流
    INTERNAL_ERROR = "INTERNAL_ERROR"        # 未预期异常兜底


# 可重试性判定表——LangGraph 依据此表决定重试还是走分支
RETRYABLE = {
    ErrorCode.TIMEOUT: True,
    ErrorCode.UPSTREAM_ERROR: True,
    ErrorCode.RATE_LIMITED: True,
    ErrorCode.INVALID_PARAM: False,
    ErrorCode.NOT_FOUND: False,
    ErrorCode.PERMISSION_DENIED: False,
    ErrorCode.INTERNAL_ERROR: False,
}


class ToolError(Exception):
    """工具内部抛出的业务异常，会被装饰器统一转换为错误信封。"""

    def __init__(self, code: str, message: str, details: Optional[Dict] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def retryable(self) -> bool:
        return RETRYABLE.get(self.code, False)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _meta(tool: str, trace_id: str, latency_ms: int, extra: Optional[Dict] = None) -> Dict:
    m = {
        "tool": tool,
        "version": config.MCP_TOOL_VERSION,
        "trace_id": trace_id,
        "latency_ms": latency_ms,
        "ts": _now(),
    }
    if extra:
        m.update(extra)
    return m


def ok(
    data: Any,
    tool: str,
    trace_id: str = "",
    latency_ms: int = 0,
    meta_extra: Optional[Dict] = None,
) -> Dict[str, Any]:
    return {
        "ok": True,
        "data": data,
        "error": None,
        "meta": _meta(tool, trace_id, latency_ms, meta_extra),
    }


def err(
    code: str,
    message: str,
    tool: str,
    trace_id: str = "",
    latency_ms: int = 0,
    details: Optional[Dict] = None,
    meta_extra: Optional[Dict] = None,
) -> Dict[str, Any]:
    return {
        "ok": False,
        "data": None,
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "retryable": RETRYABLE.get(code, False),
        },
        "meta": _meta(tool, trace_id, latency_ms, meta_extra),
    }
