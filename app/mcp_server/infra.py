# -*- coding: utf-8 -*-
"""
L3 · MCP 工具工程化基座：超时控制 / 调用限流 / 日志埋点 / 异常兜底

所有横切关注点收敛到一个 @tool_endpoint 装饰器，工具实现只写纯业务逻辑，
既避免每个工具重复写 try/except，也保证审计口径【绝对一致】。

调用链路：
  请求 → 限流闸门 → 权限校验 → 超时守护执行 → 异常归一化 → 结构化日志 → 返回信封
"""
from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any, Callable, Dict, Optional

import config
from app.mcp_server.envelope import ErrorCode, ToolError, err, ok

# --------------------------------------------------------------------------
# 1) 结构化日志
# --------------------------------------------------------------------------
_logger: Optional[logging.Logger] = None
_log_lock = threading.Lock()


class _JsonFormatter(logging.Formatter):
    """输出 JSON Lines，便于直接接入 ELK / Loki / 云日志服务。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if hasattr(record, "audit"):
            payload.update(record.audit)  # type: ignore[attr-defined]
        return json.dumps(payload, ensure_ascii=False)


def get_logger() -> logging.Logger:
    global _logger
    if _logger is None:
        with _log_lock:
            if _logger is None:
                lg = logging.getLogger("mcp")
                lg.setLevel(getattr(logging, config.MCP_LOG_LEVEL, logging.INFO))
                lg.propagate = False
                if not lg.handlers:
                    fmt = (
                        _JsonFormatter()
                        if config.MCP_LOG_JSON
                        else logging.Formatter("%(asctime)s %(levelname)s %(message)s")
                    )
                    sh = logging.StreamHandler()
                    sh.setFormatter(fmt)
                    lg.addHandler(sh)
                    try:
                        log_dir = config.resolve_path(config.MCP_LOG_DIR)
                        os.makedirs(log_dir, exist_ok=True)
                        fh = logging.FileHandler(
                            os.path.join(log_dir, "mcp_tools.log"), encoding="utf-8"
                        )
                        fh.setFormatter(fmt)
                        lg.addHandler(fh)
                    except OSError:
                        pass  # 只读文件系统等场景下降级为仅控制台输出
                _logger = lg
    return _logger


def _preview(obj: Any, limit: int) -> str:
    """入参预览并截断——避免把大段案情描述等敏感长文本完整落盘。"""
    try:
        s = json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        s = str(obj)
    return s if len(s) <= limit else s[:limit] + f"...<+{len(s) - limit}chars>"


def _digest(obj: Any) -> str:
    """结果摘要——审计需要证明"返回过什么"，但不必存全文。"""
    try:
        s = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        s = str(obj)
    return hashlib.md5(s.encode("utf-8")).hexdigest()[:12]


# --------------------------------------------------------------------------
# 2) 令牌桶限流
# --------------------------------------------------------------------------
class TokenBucket:
    """线程安全令牌桶：稳态 rate 次/秒，允许 capacity 的突发。"""

    def __init__(self, rate: float, capacity: int):
        self.rate = rate
        self.capacity = capacity
        self._tokens = float(capacity)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, max_wait: float = 0.0) -> bool:
        deadline = time.monotonic() + max_wait
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(
                    self.capacity, self._tokens + (now - self._last) * self.rate
                )
                self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return True
                need = (1.0 - self._tokens) / self.rate
            if time.monotonic() + need > deadline:
                return False
            time.sleep(min(need, 0.05))


_buckets: Dict[str, TokenBucket] = {}
_bucket_lock = threading.Lock()


def get_bucket(tool: str) -> TokenBucket:
    """按工具名维度限流——避免某个重工具（如带 rerank 的检索）拖垮全部能力。"""
    if tool not in _buckets:
        with _bucket_lock:
            if tool not in _buckets:
                _buckets[tool] = TokenBucket(
                    config.MCP_RATE_LIMIT_QPS, config.MCP_RATE_LIMIT_BURST
                )
    return _buckets[tool]


# --------------------------------------------------------------------------
# 3) 超时守护
# --------------------------------------------------------------------------
# 说明：Windows 无 signal.alarm，且 Python 无法安全强杀线程，因此采用
# "线程池 + future.result(timeout)" 方案 —— 超时后【调用方立即返回 TIMEOUT】，
# 后台线程自然跑完即结束。这要求工具实现必须是 READ 幂等、无副作用的，
# 本层 3 个工具均满足该前提。WRITE 类工具须改用进程级隔离或事务补偿。
_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="mcp-tool")


def run_with_timeout(fn: Callable, timeout: float, *args, **kwargs):
    future = _executor.submit(fn, *args, **kwargs)
    try:
        return future.result(timeout=timeout)
    except FuturesTimeout:
        future.cancel()
        raise ToolError(
            ErrorCode.TIMEOUT,
            f"工具执行超过 {timeout}s 未返回",
            {"timeout_s": timeout},
        )


# --------------------------------------------------------------------------
# 4) 权限校验（RBAC）
#
# 真值表已上收到 app/security/rbac.py —— 接口层、编排层、工具层共用同一份判定，
# 避免过去"工具层一张表、auth 里硬编码 admin、写接口完全不判"的三头马车。
# 这里只做转出，保持 `from app.mcp_server.infra import check_permission` 等旧引用可用。
# --------------------------------------------------------------------------
from app.security.rbac import (  # noqa: E402
    ALL_PERMISSIONS,
    ROLE_PERMISSIONS,
    check_permission,
    permissions_of,
)


# --------------------------------------------------------------------------
# 5) 统一工具装饰器
# --------------------------------------------------------------------------
def tool_endpoint(
    name: str,
    timeout: Optional[float] = None,
    permission: str = "READ",
    rate_limited: bool = True,
):
    """
    把普通函数封装为标准 MCP 工具端点。

    被装饰函数签名：fn(**params) -> data(dict)
      - 正常返回业务数据 dict，装饰器自动包成成功信封
      - 参数问题请 raise ToolError(ErrorCode.INVALID_PARAM, ...)
      - 其余异常一律兜底为 UPSTREAM_ERROR / INTERNAL_ERROR
    """

    def decorator(fn: Callable[..., Dict[str, Any]]):
        @functools.wraps(fn)
        def wrapper(**params) -> Dict[str, Any]:
            log = get_logger()
            trace_id = params.pop("trace_id", None) or uuid.uuid4().hex[:16]
            role = params.pop("role", None)
            t0 = time.perf_counter()

            def _ms() -> int:
                return int((time.perf_counter() - t0) * 1000)

            def _audit(ok_flag: bool, code: str = "", digest: str = "", extra=None):
                rec = {
                    "event": "tool_call",
                    "tool": name,
                    "trace_id": trace_id,
                    "role": role or "anonymous",
                    "ok": ok_flag,
                    "error_code": code,
                    "latency_ms": _ms(),
                    "params": _preview(params, config.MCP_LOG_PARAM_PREVIEW),
                    "result_digest": digest,
                }
                if extra:
                    rec.update(extra)
                lvl = logging.INFO if ok_flag else logging.WARNING
                if ok_flag and _ms() > config.MCP_SLOW_CALL_MS:
                    lvl = logging.WARNING
                    rec["slow_call"] = True
                log.log(lvl, f"{name} {'OK' if ok_flag else code}", extra={"audit": rec})

            # --- 权限 ---
            if not check_permission(role, permission):
                _audit(False, ErrorCode.PERMISSION_DENIED)
                return err(
                    ErrorCode.PERMISSION_DENIED,
                    f"角色 {role or 'anonymous'} 无权调用 {name}（需 {permission}）",
                    name, trace_id, _ms(),
                )

            # --- 限流 ---
            if rate_limited and config.MCP_RATE_LIMIT_ENABLED:
                if not get_bucket(name).acquire(config.MCP_RATE_LIMIT_WAIT):
                    _audit(False, ErrorCode.RATE_LIMITED)
                    return err(
                        ErrorCode.RATE_LIMITED,
                        f"{name} 调用过于频繁，请稍后重试",
                        name, trace_id, _ms(),
                        details={"qps_limit": config.MCP_RATE_LIMIT_QPS},
                    )

            # --- 执行 + 超时 + 异常归一化 ---
            tmo = timeout if timeout is not None else config.MCP_TOOL_TIMEOUT
            try:
                data = run_with_timeout(fn, tmo, **params)
            except ToolError as e:
                _audit(False, e.code)
                return err(e.code, e.message, name, trace_id, _ms(), e.details)
            except (FileNotFoundError, OSError, ImportError) as e:
                _audit(False, ErrorCode.UPSTREAM_ERROR)
                return err(
                    ErrorCode.UPSTREAM_ERROR,
                    f"依赖资源不可用: {e}", name, trace_id, _ms(),
                    details={"exception": type(e).__name__},
                )
            except Exception as e:  # 最后兜底，绝不把裸异常抛给上层
                log.exception("工具 %s 未预期异常", name)
                _audit(False, ErrorCode.INTERNAL_ERROR)
                return err(
                    ErrorCode.INTERNAL_ERROR,
                    f"内部错误: {e}", name, trace_id, _ms(),
                    details={"exception": type(e).__name__},
                )

            digest = _digest(data)
            _audit(True, digest=digest,
                   extra={"result_count": len(data.get("items", [])) if isinstance(data, dict) else 0})
            return ok(data, name, trace_id, _ms(), meta_extra={"result_digest": digest})

        wrapper.__mcp_tool_name__ = name          # type: ignore[attr-defined]
        wrapper.__mcp_permission__ = permission   # type: ignore[attr-defined]
        return wrapper

    return decorator
