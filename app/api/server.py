# -*- coding: utf-8 -*-
"""
接口层 · 零依赖 RESTful 服务（Python 标准库实现）

为什么不用 FastAPI：
  本环境未安装 fastapi / starlette / sse-starlette（仅 uvicorn 在位），
  为不阻塞交付、保证离线可跑，这里用标准库 http.server 实现完整能力。
  本模块是**唯一**的 HTTP 入口；业务逻辑一律下沉在 service.py，
  将来若切换到 ASGI，只需另写一层传输适配，不必改动业务。

能力：
  · POST {MOUNT}/query        —— body 见 schemas.QueryRequest；stream=true 时返回 SSE 流
  · POST {MOUNT}/query/resume —— 提交人工复核结论（approve/revise/reject），从中断点恢复
  · GET  {MOUNT}/query/pending—— 查询某会话是否卡在人工复核（前端刷新后恢复待办）
  · POST {MOUNT}/auth/login   —— OAuth2 密码模式登录，返回 Bearer JWT
  · POST {MOUNT}/auth/register—— 仅 admin 可建用户（建到自身租户）
  · GET  {MOUNT}/auth/users   —— 仅 admin：列出本租户全部用户（含禁用）
  · POST {MOUNT}/auth/users/update —— 仅 admin：改角色 / 启用禁用（不可改自己）
  · DELETE {MOUNT}/auth/users/{username} —— 仅 admin：删除用户（不可删自己）
  · GET  {MOUNT}/auth/me      —— 返回当前令牌对应身份
  · GET  {MOUNT}/health       —— 健康检查 + 预热状态（公开，供存活探针）
  · GET  {MOUNT}/mermaid      —— Graph 拓扑源码（需认证）
  · POST {MOUNT}/cases/search —— 类案检索独立端点（需认证，知识扩面）
  · 统一 JSON 信封（code/message/data/trace_id）
  · 请求级令牌桶限流（config.API_RATE_LIMIT_*）
  · 请求级超时（config.API_REQUEST_TIMEOUT，非流式 504）
  · 认证：AUTH_ENABLED=1 时，除 /health 与 /auth/login 外所有接口需 Bearer JWT；
          =0 时退回匿名调试模式（与改造前行为一致）。

【本服务不再提供网页】
  界面是桌面客户端（main.py --app → app/client/launcher.py → desktop/bin/ClpShell.exe），
  界面资源由客户端外壳从本地目录加载，**不经过本服务**。本服务只提供 JSON / SSE /
  文件下载，根路径与 /vendor/* 一律 404 —— 不存在"用浏览器打开就能用"的入口。
  保留本服务是因为它是客户端的本地后端，同时也是脚本 / 第三方系统集成用的编程接口。

【桌面客户端模式（allowed_origins 非空）】
  服务只监听 127.0.0.1，并且只接受"本机界面"发起的浏览器式请求：
    · Origin 头必须是外壳的虚拟主机来源（http://clp.localhost）；
    · Host 头必须是 127.0.0.1 / localhost（防 DNS 重绑定）。
  没有 Origin 头的请求（脚本、探针、第三方集成）不受影响。
  这层校验的意义：本机端口对同一台机器上的所有浏览器页面都是可达的，
  若不校验，用户在别处打开的任意网页都能向本机 API 发请求。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional
from urllib.parse import parse_qs

import config
from app.api import schemas
from app.api import case_store, export_docx, doc_import
from app.api.service import (ServiceError, health, mermaid, pending_state,
                             resume_query, resume_stream_query, run_query,
                             stream_query)
from app.observability.logging import get_logger
from app.security import auth as auth_mod
from app.security import rbac

_logger = get_logger("api.server")


class _TokenBucket:
    """进程内令牌桶，按 config.API_RATE_LIMIT_* 限流。"""

    def __init__(self, qps: float, burst: int):
        self.qps = qps
        self.burst = burst
        self.tokens = float(burst)
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self, wait: float) -> bool:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.burst, self.tokens + self.qps * (now - self.last))
                self.last = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return True
            time.sleep(0.01)
        return False


class _Handler(BaseHTTPRequestHandler):
    # 复用连接，配合 SSE 长流
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静默默认访问日志（审计由 observability 负责）
        return

    def _origin_allowed(self) -> bool:
        """
        桌面客户端模式下的来源校验。

        本机端口对同一台机器上的所有网页都是可达的。客户端把 API 绑在 127.0.0.1
        之后，如果不校验来源，用户在别处打开的任意网页都能向本机 API 发请求
        （浏览器只是不让它读响应，"发出去"这件事本身拦不住）。所以这里直接拒掉：
          · Origin 不是外壳来源的请求（跨站 / file:// / 沙箱页）；
          · Host 不是 127.0.0.1 / localhost 的请求（DNS 重绑定）。
        没有 Origin 头的请求（脚本、探针、第三方集成）不在此列。
        """
        allowed = getattr(self.server, "allowed_origins", None)
        if not allowed:
            return True
        origin = self.headers.get("Origin")
        if origin is not None and origin not in allowed:
            return False
        host = (self.headers.get("Host") or "").strip().lower()
        return host.startswith("127.0.0.1") or host.startswith("localhost") or host.startswith("[::1]")

    def _guard(self) -> bool:
        """来源校验的统一入口：False 表示已写过 403 响应，调用方应立即 return。"""
        if self._origin_allowed():
            return True
        self._json(403, schemas.fail(403, "拒绝跨来源访问：本接口仅供本机客户端界面调用"))
        return False

    def _cors(self):
        allowed = getattr(self.server, "allowed_origins", None)
        origin = self.headers.get("Origin")
        if allowed:
            if origin in allowed:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
        else:
            self.send_header("Access-Control-Allow-Origin", "*")
        # DELETE 必须列进白名单：客户端界面（http://clp.localhost）与本服务（http://127.0.0.1）
        # 是两个来源，删除类请求先发预检；漏掉 DELETE 时浏览器会直接拦掉整个请求，
        # 服务端收不到、界面也只看到"点了没反应"。
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def do_OPTIONS(self):
        if not self._guard():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------------ 鉴权
    def _authenticate(self) -> Optional["auth_mod.Principal"]:
        """校验请求身份；失败则直接返回 401（带 WWW-Authenticate）。成功返回 Principal。"""
        try:
            return auth_mod.require_principal(self.headers)
        except auth_mod.AuthError as e:
            self._json(e.status, schemas.fail(e.status, e.message),
                       auth_header='Bearer realm="criminal-law-platform"')
            return None

    def _require(self, principal: "auth_mod.Principal", permission: str) -> bool:
        """
        【RBAC 强制点】校验 principal 是否具备指定权限，不足则直接回 403。

        以前这些写接口只做了"登录了没"的判断（_authenticate），
        任何角色登录后都能建案件、改报告、导出文书——RBAC 表里定义的 WRITE
        没有任何一处代码在检查它。现在写类端点一律先过这一关。

        返回 True 表示放行；False 表示已经写过响应，调用方应立即 return。
        """
        if rbac.check_permission(principal.role, permission):
            return True
        self._json(403, schemas.fail(
            403,
            f"角色 {principal.role}（{rbac.ROLE_LABELS.get(principal.role, principal.role)}）"
            f"无权执行该操作，需 {permission} 权限",
        ))
        return False

    def _read_payload(self) -> "tuple[Optional[Dict[str, Any]], Optional[str]]":
        """读取请求体，兼容 JSON 与 application/x-www-form-urlencoded（OAuth2 密码流）。"""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(length) if length else b"{}"
        except Exception:  # noqa: BLE001
            raw = b"{}"
        ct = self.headers.get("Content-Type", "") or ""
        if "application/x-www-form-urlencoded" in ct:
            form = parse_qs(raw.decode("utf-8"))
            return {k: (v[0] if v else "") for k, v in form.items()}, None
        try:
            return (json.loads(raw.decode("utf-8") or "{}") if raw.strip() else {}), None
        except Exception as e:  # noqa: BLE001
            return None, f"请求体解析失败：{e}"

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]
        if path == f"{config.API_MOUNT_PATH}/health":
            self._json(200, health())
            return
        if path == f"{config.API_MOUNT_PATH}/auth/me":
            self._auth_me()
            return
        # 用户管理：列出本租户全部用户（需 ADMIN）
        if path == f"{config.API_MOUNT_PATH}/auth/users":
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "ADMIN"):
                return
            self._auth_users_list(principal)
            return
        if path == f"{config.API_MOUNT_PATH}/query/pending":
            principal = self._authenticate()
            if principal is None:
                return
            self._query_pending(principal)
            return
        if path == f"{config.API_MOUNT_PATH}/mermaid":
            if self._authenticate() is None:
                return
            body = mermaid().encode("utf-8")
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # ---------- 案件管理（需认证） ----------
        if path == f"{config.API_MOUNT_PATH}/cases":
            principal = self._authenticate()
            if principal is None:
                return
            self._cases_list(principal)
            return
        if path.startswith(f"{config.API_MOUNT_PATH}/cases/"):
            principal = self._authenticate()
            if principal is None:
                return
            cid = path[len(f"{config.API_MOUNT_PATH}/cases/"):].strip("/")
            self._cases_detail(principal, cid)
            return

        # 界面不走本服务：根路径 / /index.html / /vendor/* 一律 404
        self._json(404, schemas.fail(404, "not found"))

    # ------------------------------------------------------------------ POST
    def do_POST(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]

        # 公开端点（无需认证）
        if path == f"{config.API_MOUNT_PATH}/auth/login":
            self._auth_login()
            return
        # 受保护端点（需 admin）
        if path == f"{config.API_MOUNT_PATH}/auth/register":
            self._auth_register()
            return
        # 用户管理：修改角色 / 启用禁用（需 ADMIN）
        if path == f"{config.API_MOUNT_PATH}/auth/users/update":
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "ADMIN"):
                return
            self._auth_users_update(principal)
            return
        # 类案检索独立端点（需认证；READ 权限由工具层 RBAC 把关）
        if path == f"{config.API_MOUNT_PATH}/cases/search":
            principal = self._authenticate()
            if principal is None:
                return
            self._cases_search(principal)
            return

        # ---------- 案件管理 + 导出（需认证 + WRITE 权限） ----------
        # 这些都是会改动业务数据 / 产出正式文件的操作，
        # 只判"是否登录"是不够的：legal_staff、auditor 不应具备这些能力。
        base = f"{config.API_MOUNT_PATH}/cases"
        if path == base:
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "WRITE"):
                return
            self._cases_create(principal)
            return
        if path.startswith(base + "/"):
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "WRITE"):
                return
            rest = path[len(base) + 1:].strip("/")
            parts = rest.split("/")
            cid = parts[0]
            action = parts[1] if len(parts) > 1 else ""
            self._cases_action(principal, cid, action)
            return
        if path == f"{config.API_MOUNT_PATH}/export/docx":
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "WRITE"):
                return
            self._export_docx(principal)
            return

        # ---------- 人工复核：提交结论并从中断点恢复（需认证 + 复核权限） ----------
        if path == f"{config.API_MOUNT_PATH}/query/resume":
            principal = self._authenticate()
            if principal is None:
                return
            self._query_resume(principal)
            return

        # 业务主接口（需认证）
        if path != f"{config.API_MOUNT_PATH}/query":
            self._json(404, schemas.fail(404, "not found"))
            return

        principal = self._authenticate()
        if principal is None:
            return

        # ---------- 限流 ----------
        bucket = getattr(self.server, "bucket", None)
        if bucket is not None and config.API_RATE_LIMIT_ENABLED:
            if not bucket.acquire(config.API_RATE_LIMIT_WAIT):
                self._json(429, schemas.fail(429, "请求过于频繁，请稍后重试"))
                return

        # ---------- 解析请求体 ----------
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception as e:  # noqa: BLE001
            self._json(400, schemas.fail(400, f"请求体解析失败：{e}"))
            return

        req, err = schemas.parse_query_request(payload)
        if err:
            self._json(400, schemas.fail(400, err))
            return

        # ---------- 流式 / 非流式 ----------
        if req.stream:
            self._stream(req, principal)
        else:
            self._sync(req, principal)

    # ----------------------------------------------------------- 删除端点（案件）
    def do_DELETE(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]
        # 用户管理：删除用户（需 ADMIN，不能删自己）
        users_base = f"{config.API_MOUNT_PATH}/auth/users/"
        if path.startswith(users_base):
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "ADMIN"):
                return
            uname = path[len(users_base):].strip("/").strip()
            if not uname:
                self._json(400, schemas.fail(400, "缺少用户名"))
                return
            self._auth_users_delete(principal, uname)
            return
        base = f"{config.API_MOUNT_PATH}/cases"
        if path.startswith(base + "/"):
            principal = self._authenticate()
            if principal is None:
                return
            if not self._require(principal, "WRITE"):
                return
            rest = path[len(base) + 1:].strip("/")
            parts = [p for p in rest.split("/") if p]
            # DELETE /cases/{case_id}/report/{report_id} —— 删除单份报告
            if len(parts) >= 3 and parts[1] == "report":
                cid, rid = parts[0], parts[2]
                deleted = case_store.delete_report(principal.tenant_id, cid, rid)
                if not deleted:
                    self._json(404, schemas.fail(404, "报告不存在"))
                    return
                self._json(200, schemas.ok({"case_id": cid, "report_id": rid, "deleted": True}))
                return
            # DELETE /cases/{case_id}/doc/{doc_id} —— 删除单份导入文书
            if len(parts) >= 3 and parts[1] == "doc":
                cid, did = parts[0], parts[2]
                deleted = case_store.delete_doc(principal.tenant_id, cid, did)
                if not deleted:
                    self._json(404, schemas.fail(404, "文书不存在"))
                    return
                self._json(200, schemas.ok({"case_id": cid, "doc_id": did, "deleted": True}))
                return
            # DELETE /cases/{case_id} —— 删除整个案件（级联清报告与导入文书）
            if len(parts) == 1:
                cid = parts[0]
                deleted = case_store.delete(principal.tenant_id, cid)
                if not deleted:
                    self._json(404, schemas.fail(404, "案件不存在"))
                    return
                self._json(200, schemas.ok({"id": cid, "deleted": True}))
                return
            self._json(400, schemas.fail(400, "非法的删除路径"))
            return
        self._json(404, schemas.fail(404, "not found"))

    # ----------------------------------------------------------- 认证端点实现
    def _auth_login(self):
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        username = (payload.get("username") or "").strip()
        password = payload.get("password") or ""
        if not username or not password:
            self._json(400, schemas.fail(400, "用户名与密码必填"))
            return
        principal = auth_mod.authenticate(username, password)
        if principal is None:
            self._json(401, schemas.fail(401, "用户名或密码错误"),
                       auth_header='Bearer realm="criminal-law-platform"')
            return
        token = auth_mod.issue_token(principal)
        self._json(200, schemas.ok({
            "access_token": token,
            "token_type": "bearer",
            "expires_in": config.AUTH_ACCESS_TOKEN_EXPIRE_MIN * 60,
            "user": principal.to_public(),
        }))

    def _auth_register(self):
        principal = self._authenticate()
        if principal is None:
            return
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        try:
            rec = auth_mod.create_user(
                username=(payload.get("username") or "").strip(),
                password=payload.get("password") or "",
                role=(payload.get("role") or config.AUTH_DEFAULT_ROLE),
                tenant_id=(payload.get("tenant_id") or principal.tenant_id),
                display_name=payload.get("display_name") or "",
                actor=principal,
            )
        except auth_mod.AuthError as e:
            self._json(e.status, schemas.fail(e.status, e.message))
            return
        self._json(200, schemas.ok({
            "username": rec.username, "tenant_id": rec.tenant_id,
            "role": rec.role, "display_name": rec.display_name, "active": rec.active,
        }))

    def _auth_me(self):
        principal = self._authenticate()
        if principal is None:
            return
        self._json(200, schemas.ok(principal.to_public()))

    def _auth_users_list(self, principal: "auth_mod.Principal"):
        """GET {MOUNT}/auth/users —— 列出本租户全部用户（仅 admin）。"""
        try:
            rows = auth_mod.list_users(principal.tenant_id, actor=principal)
        except auth_mod.AuthError as e:
            self._json(e.status, schemas.fail(e.status, e.message))
            return
        data = [{
            "username": r.username, "tenant_id": r.tenant_id, "role": r.role,
            "display_name": r.display_name, "active": r.active,
        } for r in rows]
        self._json(200, schemas.ok({"users": data, "total": len(data)}))

    def _auth_users_update(self, principal: "auth_mod.Principal"):
        """POST {MOUNT}/auth/users/update —— 改角色 / 启用禁用（仅 admin）。"""
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        username = (payload.get("username") or "").strip()
        if not username:
            self._json(400, schemas.fail(400, "username 不能为空"))
            return
        role = payload.get("role")
        active = payload.get("active")
        # 兼容字符串 "true"/"false"（表单或 JSON 都可能传）
        if isinstance(active, str):
            active = active.strip().lower() in ("1", "true", "yes", "on")
        try:
            rec = auth_mod.update_user(
                username, actor=principal, role=role, active=active)
        except auth_mod.AuthError as e:
            self._json(e.status, schemas.fail(e.status, e.message))
            return
        self._json(200, schemas.ok({
            "username": rec.username, "role": rec.role, "active": rec.active,
        }))

    def _auth_users_delete(self, principal: "auth_mod.Principal", username: str):
        """DELETE {MOUNT}/auth/users/{username} —— 删除用户（仅 admin，不能删自己）。"""
        try:
            auth_mod.delete_user(username, actor=principal)
        except auth_mod.AuthError as e:
            self._json(e.status, schemas.fail(e.status, e.message))
            return
        self._json(200, schemas.ok({"username": username, "deleted": True}))

    # ----------------------------------------------------- 人工复核端点
    def _query_resume(self, principal: "auth_mod.Principal"):
        """
        POST {MOUNT}/query/resume
          body: {session_id, action: approve|revise|reject, comment, stream?}

        把复核结论送回被 interrupt() 暂停的链路，跑完剩余节点。
        权限在 service._assert_can_review 里判（WRITE 或 AUDIT），
        这里只做协议转换与错误码映射。
        """
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        req, err = schemas.parse_resume_request(payload)
        if err:
            self._json(400, schemas.fail(400, err))
            return

        if req.stream:
            # 复用同一套 SSE 通道：前端不需要为"恢复"写第二份渲染逻辑
            try:
                gen = resume_stream_query(req, principal=principal)
            except ServiceError as e:
                self._json(e.code, schemas.fail(e.code, e.message))
                return
            self._sse(gen)
            return

        try:
            data = resume_query(req, principal=principal)
        except ServiceError as e:
            self._json(e.code, schemas.fail(e.code, e.message))
            return
        except Exception as e:  # noqa: BLE001
            self._json(500, schemas.fail(500, f"内部错误：{e}"))
            return
        self._json(200, schemas.ok(data, (data.get("summary") or {}).get("trace_id", "")))

    def _query_pending(self, principal: "auth_mod.Principal"):
        """GET {MOUNT}/query/pending?session_id=xxx —— 客户端重启后把待复核任务连同完整报告捞回来。"""
        sid = (self._query_param("session_id") or "").strip()
        if not sid:
            self._json(400, schemas.fail(400, "session_id 不能为空"))
            return
        try:
            snap = pending_state(sid, principal=principal)
        except Exception as e:  # noqa: BLE001
            self._json(500, schemas.fail(500, f"内部错误：{e}"))
            return
        data = {"session_id": sid, "pending": snap is not None, "interrupt": None,
                "answer": "", "citations": [], "timeline": [], "meta": {}, "summary": {},
                "can_review": rbac.check_any(principal.role, rbac.review_permissions())}
        if snap:
            data.update(snap)
        self._json(200, schemas.ok(data))

    # ----------------------------------------------------- 类案检索端点
    @staticmethod
    def _coerce_int(v, default):
        try:
            return int(v)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _map_tool_error(env):
        """把 MCP 工具信封错误码映射为 HTTP 状态码 + 文案。"""
        _code_map = {
            "INVALID_PARAM": 400,
            "NOT_FOUND": 404,
            "PERMISSION_DENIED": 403,
            "RATE_LIMITED": 429,
            "TIMEOUT": 504,
            "UPSTREAM_ERROR": 503,
            "INTERNAL_ERROR": 500,
        }
        err = env.get("error") or {}
        ec = err.get("code", "INTERNAL_ERROR")
        return _code_map.get(ec, 500), err.get("message", "检索失败")

    def _cases_search(self, principal: "auth_mod.Principal"):
        """类案检索独立端点：复用 case.search_precedents MCP 工具（统一经 tools.invoke 通道）。"""
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        query = (payload.get("query") or "").strip()
        if not query:
            self._json(400, schemas.fail(400, "query 不能为空"))
            return

        # 限流（与 /query 共用令牌桶）
        bucket = getattr(self.server, "bucket", None)
        if bucket is not None and config.API_RATE_LIMIT_ENABLED:
            if not bucket.acquire(config.API_RATE_LIMIT_WAIT):
                self._json(429, schemas.fail(429, "请求过于频繁，请稍后重试"))
                return

        trace_id = uuid.uuid4().hex[:16]
        params = {
            "query": query,
            "trace_id": trace_id,
            "top_k": self._coerce_int(payload.get("top_k"), config.CASE_TOP_K),
            "crime_type": payload.get("crime_type") or None,
            "use_rerank": payload.get("use_rerank"),
            "include_scores": bool(payload.get("include_scores", False)),
            "snippet_chars": self._coerce_int(payload.get("snippet_chars"), None)
                              if payload.get("snippet_chars") is not None else None,
        }
        # 清理：Optional 字段为 None 时剔除，交由工具按 schema 默认值填充
        clean = {k: v for k, v in params.items()
                 if v is not None or k in ("query", "trace_id")}

        try:
            from app.graph import tools
            # role 走 invoke 的显式形参，不再混在业务 params 里（见 tools.invoke 注释）
            env, _rec = tools.invoke(
                "case.search_precedents", clean, trace_id, role=principal.role)
        except Exception as e:  # noqa: BLE001
            self._json(500, schemas.fail(500, f"内部错误：{e}"))
            return

        if not env.get("ok"):
            code, msg = self._map_tool_error(env)
            self._json(code, schemas.fail(code, msg, trace_id))
            return
        self._json(200, schemas.ok(env["data"], trace_id))

    # ----------------------------------------------------- 案件管理端点
    def _query_param(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """从 URL 查询串取参数。"""
        from urllib.parse import parse_qs

        parts = self.path.split("?", 1)
        if len(parts) < 2:
            return default
        d = parse_qs(parts[1])
        v = d.get(key)
        return v[0] if v else default

    def _cases_list(self, principal: "auth_mod.Principal"):
        status = self._query_param("status")
        rows = case_store.list_cases(principal.tenant_id, status or None)
        self._json(200, schemas.ok({"cases": rows, "total": len(rows)}))

    def _cases_detail(self, principal: "auth_mod.Principal", case_id: str):
        case = case_store.get(principal.tenant_id, case_id)
        if not case:
            self._json(404, schemas.fail(404, "案件不存在"))
            return
        self._json(200, schemas.ok(case))

    def _cases_create(self, principal: "auth_mod.Principal"):
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        title = (payload.get("title") or "").strip()
        if not title:
            self._json(400, schemas.fail(400, "案件标题不能为空"))
            return
        case = case_store.create(
            principal.tenant_id, title, payload.get("description") or "",
            status=payload.get("status") or "active",
        )
        self._json(200, schemas.ok(case))

    def _cases_action(self, principal: "auth_mod.Principal", case_id: str, action: str):
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        if action == "update":
            case = case_store.update(
                principal.tenant_id, case_id,
                title=payload.get("title"), description=payload.get("description"),
                status=payload.get("status"),
            )
            if not case:
                self._json(404, schemas.fail(404, "案件不存在"))
                return
            self._json(200, schemas.ok(case))
            return
        if action == "archive":
            case = case_store.archive(principal.tenant_id, case_id)
            if not case:
                self._json(404, schemas.fail(404, "案件不存在"))
                return
            self._json(200, schemas.ok(case))
            return
        if action == "upload":
            text, note = doc_import.parse_document(
                payload.get("filename") or "", payload.get("data") or "")
            if text is None:
                self._json(422, schemas.fail(422, note))
                return
            # 追加一份导入文书（不再覆盖 description，支持多份 + 后续逐份删除）
            case = case_store.add_doc(
                principal.tenant_id, case_id,
                payload.get("filename") or "", text)
            if not case:
                self._json(404, schemas.fail(404, "案件不存在"))
                return
            self._json(200, schemas.ok({"case": case, "note": note,
                                        "imported_chars": len(text)}))
            return
        if action == "report":
            case = case_store.add_report(
                principal.tenant_id, case_id,
                payload.get("report_text") or "", payload.get("citations"),
            )
            if not case:
                self._json(404, schemas.fail(404, "案件不存在"))
                return
            self._json(200, schemas.ok(case))
            return
        self._json(400, schemas.fail(400, "未知的案件操作"))

    # ----------------------------------------------------- 导出端点
    def _export_docx(self, principal: "auth_mod.Principal"):
        payload, err = self._read_payload()
        if err:
            self._json(400, schemas.fail(400, err))
            return
        answer = payload.get("answer") or ""
        citations = payload.get("citations") or []
        title = payload.get("title") or "刑法智能合规平台 · 分析报告"
        try:
            docx = export_docx.build_docx(answer, citations, title)
        except Exception as e:  # noqa: BLE001
            self._json(500, schemas.fail(500, f"导出失败：{e}"))
            return
        self._send_file(
            docx, "report.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def _send_file(self, data: bytes, filename: str, content_type: str):
        """以附件形式返回二进制文件（支持中文文件名）。"""
        from urllib.parse import quote

        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        disp = (f'attachment; filename="report.docx"; '
                f"filename*=UTF-8''{quote(filename)}")
        self.send_header("Content-Disposition", disp)
        self.end_headers()
        self.wfile.write(data)

    # --------------------------------------------------------------- 业务执行
    def _sync(self, req: schemas.QueryRequest, principal: Optional["auth_mod.Principal"]):
        """非流式：在带超时的工作线程里执行，超时返回 504。"""
        result: Dict[str, Any] = {}
        exc: Dict[str, Any] = {}
        ready = threading.Event()

        def work():
            try:
                data = run_query(req, principal=principal)
                result["data"] = data
            except Exception as e:  # noqa: BLE001
                exc["e"] = e

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(timeout=config.API_REQUEST_TIMEOUT)
        if t.is_alive():
            self._json(504, schemas.fail(504, "请求处理超时"))
            return
        if "e" in exc:
            e = exc["e"]
            if isinstance(e, ServiceError):
                self._json(e.code, schemas.fail(e.code, e.message))
                return
            self._json(500, schemas.fail(500, f"内部错误：{e}"))
            return
        self._json(200, schemas.ok(result["data"], result["data"].get("summary", {}).get("trace_id", "")))

    def _stream(self, req: schemas.QueryRequest, principal: Optional["auth_mod.Principal"]):
        """流式：把 runner 事件逐条包成 SSE 的 data: 行推送。"""
        self._sse(stream_query(req, principal=principal))

    def _sse(self, events):
        """SSE 通道（首跑与人工复核恢复共用）。events 是产出 dict 的生成器。"""
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        # 不使用 chunked：逐条事件直接 flush，流结束后关闭连接，
        # 客户端读到 EOF 即结束（避免 keep-alive 下客户端 recv 永久阻塞）。
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for ev in events:
                line = "data: " + json.dumps(ev, ensure_ascii=False) + "\n\n"
                self.wfile.write(line.encode("utf-8"))
                self.wfile.flush()
            self.wfile.write("data: [DONE]\n\n".encode("utf-8"))
            self.wfile.flush()
        except Exception as e:  # noqa: BLE001 — 流中途异常也要给结束标记，避免前端挂起
            self.wfile.write(
                ("data: " + json.dumps({"type": "error", "message": f"流式中断：{e}"},
                                      ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.write("data: [DONE]\n\n".encode("utf-8"))
            self.wfile.flush()
        finally:
            # 流结束即关闭连接（HTTP/1.1 下让客户端 read() 以 EOF 收尾）
            self.close_connection = True

    def _json(self, code: int, obj: Dict[str, Any], auth_header: Optional[str] = None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        if auth_header:
            self.send_header("WWW-Authenticate", auth_header)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(host: str = None, port: int = None, blocking: bool = True,
          allowed_origins=None):
    """
    启动标准化 REST 服务。
    host/port 缺省取 config.API_HOST / API_PORT。blocking=False 时返回 server 对象（供测试）。

    allowed_origins：桌面客户端传入的"允许的浏览器来源"（如 ("http://clp.localhost",)）。
      传入后启用来源校验（见 _origin_allowed），CORS 头也只回显这些来源；
      缺省（None）保持原有的宽松 CORS，脚本与第三方集成不受影响。
    """
    host = host or config.API_HOST
    port = port or config.API_PORT

    # 认证开启时，启动即初始化用户/租户存储（建表 + 引导账号）
    if config.AUTH_ENABLED:
        try:
            auth_mod.init_store()
        except Exception as e:  # noqa: BLE001
            _logger.warning("认证存储初始化失败：%s", e)

    # 案件管理存储初始化（建表，幂等）
    try:
        case_store.init()
    except Exception as e:  # noqa: BLE001
        _logger.warning("案件存储初始化失败：%s", e)

    # 重排模型预热（CPU 冷启动约 13s，提前加载避免首个请求超时；失败自动降级）
    if config.USE_RERANK:
        try:
            from app.rag import reranker

            if reranker.warmup():
                _logger.info("reranker 预热完成")
        except Exception as e:  # noqa: BLE001
            _logger.warning("reranker 预热失败（将按需懒加载/降级）: %s", e)

    httpd = ThreadingHTTPServer((host, port), _Handler)
    httpd.bucket = _TokenBucket(config.API_RATE_LIMIT_QPS, config.API_RATE_LIMIT_BURST)
    httpd.allowed_origins = tuple(allowed_origins) if allowed_origins else None
    httpd.daemon_threads = True
    _logger.info("API server listening on http://%s:%s%s (env=%s, mock=%s, auth=%s)",
                 host, port, config.API_MOUNT_PATH, config.APP_ENV, config.LLM_MOCK,
                 "on" if config.AUTH_ENABLED else "off")
    # 向量库可能不在项目目录内（项目路径含非 ASCII 字符时改用本机纯英文目录），
    # 启动时记录实际位置，否则以后排查会找不到库。
    _logger.info("向量库目录: %s%s", config.resolve_path(config.CHROMA_DIR),
                 "（项目路径含非 ASCII 字符，已改用纯英文目录）" if config.CHROMA_DIR_IS_FALLBACK else "")
    if blocking:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
    else:
        # 非阻塞模式：另起守护线程真正启动 serve_forever，否则 socket 虽已监听但无人 accept，
        # 请求会超时、且 finally 里的 httpd.shutdown() 将永久阻塞（serve_forever 从未运行）。
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


if __name__ == "__main__":
    serve()
