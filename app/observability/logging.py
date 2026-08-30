# -*- coding: utf-8 -*-
"""
可观测性 · 结构化日志底座

设计要点：
  1) 默认输出【JSON 行】日志（config.MCP_LOG_JSON），字段固定，便于 ELK/Loki 采集；
     关闭则退化为“时间 级别 名称 消息”的纯文本，便于本地肉眼排查。
  2) 通过 logging.Filter 把当前请求的 trace_id 注入每一条日志，
     实现“一次请求的所有日志可用 trace_id 串联”——排障时按 trace_id 一捞到底。
  3) 全局只配置一次（_configured 哨兵），重复 import 不会叠加 handler 导致重复行。

对外 API：
  get_logger(name)            -> logging.Logger
  bind_trace(trace_id)        -> 上下文管理器，进入后该线程/协程的日志都带该 trace_id
"""
from __future__ import annotations

import contextvars
import json
import logging
import sys
import threading
import time

import config

_TRACE = contextvars.ContextVar("trace_id", default="-")

_configured = False
_config_lock = threading.Lock()


class _TraceFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = _TRACE.get()
        return True


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": getattr(record, "trace_id", "-"),
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _ensure_configured() -> None:
    """进程内仅配置一次。"""
    global _configured
    if _configured:
        return
    with _config_lock:
        if _configured:
            return
        level = getattr(logging, str(config.MCP_LOG_LEVEL).upper(), logging.INFO)
        root = logging.getLogger()
        root.setLevel(level)
        # 清掉可能由第三方库预置的 handler，保证输出形态统一
        for h in list(root.handlers):
            root.removeHandler(h)

        handler = logging.StreamHandler(sys.stdout)
        if config.MCP_LOG_JSON:
            handler.setFormatter(_JsonFormatter())
        else:
            handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)s [%(name)s] [tid=%(trace_id)s] %(message)s"))
        handler.addFilter(_TraceFilter())
        root.addHandler(handler)
        root.propagate = False
        _configured = True


def get_logger(name: str) -> logging.Logger:
    """返回带 JSON 格式 + trace_id 注入的 logger。"""
    _ensure_configured()
    return logging.getLogger(name)


class bind_trace:
    """上下文管理器：进入块后，当前上下文的日志都携带该 trace_id。"""

    def __init__(self, trace_id: str):
        self._tid = trace_id or "-"
        self._token = None

    def __enter__(self):
        self._token = _TRACE.set(self._tid)
        return self

    def __exit__(self, *exc):
        if self._token is not None:
            _TRACE.reset(self._token)
        return False
