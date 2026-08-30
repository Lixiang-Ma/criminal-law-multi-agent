# -*- coding: utf-8 -*-
"""
安全合规 · 认证与多租户隔离（JWT / OAuth2 密码流 + RBAC + 租户边界）

设计目标（对应简历「企业准入底座」）：
  1) 凭据存储：SQLite 存 tenants / users，密码用 pbkdf2_hmac(SHA256, 10万次) + 每用户盐。
  2) 登录：OAuth2 密码模式（username/password）→ 签发 HS256 JWT（access_token）。
  3) 校验：从请求头抽取 Bearer 令牌 → 验签 → 还原 Principal（sub/tenant_id/role）。
  4) 多租户隔离：会话(thread_id)、审计日志均以 tenant_id 为边界；
     服务端强制把客户端传入的 session_id 命名空间为 `{tenant_id}:{session_id}`，
     用户永远只能触达自己租户的会话——这是隔离的核心，不依赖客户端诚实。
  5) RBAC：admin / lawyer / legal_staff / auditor；仅 admin 可建用户（register）。

零依赖：仅用标准库（sqlite3 / hashlib / hmac / secrets / threading）。

线程安全：连接统一由 app.storage.connect 创建，已开启 WAL + busy_timeout，
配合建表阶段的进程内锁（_lock），可在 ThreadingHTTPServer 的多线程并发下安全读写。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import List, Optional

import config
from app import storage
from app.security import jwt as jwtmod
from app.security import rbac
from app.observability.logging import get_logger

_logger = get_logger("security.auth")

# RBAC 角色白名单（与文档/前端保持一致）
ROLES = ("admin", "lawyer", "legal_staff", "auditor")


class AuthError(Exception):
    """认证失败。携带 HTTP 状态码，便于接口层直接映射。"""

    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Principal:
    """通过校验后的可信主体（来自令牌，非客户端输入）。"""
    username: str
    tenant_id: str
    role: str
    display_name: str = ""

    def to_claims(self) -> dict:
        return {
            "sub": self.username,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "name": self.display_name or self.username,
        }

    def to_public(self) -> dict:
        """
        返回给前端的身份信息。

        除角色码外，把该角色**实际拥有的权限位**一并下发（rbac.describe_role），
        前端据此灰化"生成文书 / 新建案件 / 导出"等按钮，
        而不必在 JS 里复刻一份权限规则——那种复刻迟早会与后端漂移。
        注意这只是体验优化，真正的拦截始终在服务端。
        """
        return {
            "username": self.username,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "display_name": self.display_name or self.username,
            **rbac.describe_role(self.role),
        }


@dataclass
class UserRecord:
    username: str
    tenant_id: str
    role: str
    display_name: str
    active: bool


# --------------------------------------------------------------------------
# 存储层（SQLite）
# --------------------------------------------------------------------------
_lock = threading.Lock()
_initialized = False


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _conn() -> sqlite3.Connection:
    """
    取一条认证库连接。

    统一走 app.storage.connect —— 它负责 WAL + busy_timeout + synchronous。
    过去这里是裸 sqlite3.connect，只开了 foreign_keys：
    journal_mode 停留在默认的 DELETE（写事务独占整库），
    busy_timeout 停留在 0（抢锁失败立刻抛 database is locked）。
    登录/建号在多线程下并发写 users 表时必现锁异常，属于生产阻断级缺陷。
    """
    return storage.connect(config.AUTH_DB, foreign_keys=True)


def _hash_password(password: str, salt: bytes) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return dk.hex()


def _ensure_init() -> None:
    """惰性初始化（建表 + 引导账号），保证无论调用方是否显式 init 都能工作。"""
    global _initialized
    if _initialized:
        return
    with _lock:
        if _initialized:
            return
        c = _conn()
        try:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    id         TEXT PRIMARY KEY,
                    name       TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS users (
                    username     TEXT PRIMARY KEY,
                    tenant_id    TEXT NOT NULL,
                    role         TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL,
                    salt         TEXT NOT NULL,
                    active       INTEGER NOT NULL DEFAULT 1,
                    created_at   TEXT NOT NULL,
                    FOREIGN KEY(tenant_id) REFERENCES tenants(id)
                );
                CREATE INDEX IF NOT EXISTS idx_users_tenant ON users(tenant_id);
                """
            )
            _seed_defaults(c)
            c.commit()
        finally:
            c.close()
        _initialized = True


def _seed_defaults(c: sqlite3.Connection) -> None:
    """无用户时创建默认租户 + 管理员，避免系统“无人可登”。"""
    tid = config.AUTH_BOOTSTRAP_TENANT
    c.execute(
        "INSERT OR IGNORE INTO tenants(id, name, created_at) VALUES(?,?,?)",
        (tid, "默认租户", _now()),
    )
    n = c.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
    if n == 0:
        uname = config.AUTH_BOOTSTRAP_ADMIN_USER
        pwd = config.AUTH_BOOTSTRAP_ADMIN_PASS
        _create_user_tx(c, uname, tid, "admin", pwd, display_name="系统管理员")
        # 日志里绝不落明文口令：日志会被采集、转发、长期留存，
        # 打印引导密码等同于把管理员凭据写进日志系统。
        # 只提示"用了默认值"，具体值由部署方从环境变量自行掌握。
        using_default = pwd == "Admin@123456"
        _logger.warning(
            "认证已用引导账号初始化：username=%s（密码%s）—— "
            "生产环境请通过 /api/v1/auth/register 建号后禁用该账号",
            uname,
            "为内置默认值，必须立即修改" if using_default
            else "取自 AUTH_BOOTSTRAP_ADMIN_PASS 环境变量",
        )


def _create_user_tx(
    c: sqlite3.Connection, username: str, tenant_id: str, role: str,
    password: str, display_name: str = "",
) -> None:
    salt = os.urandom(16)
    phash = _hash_password(password, salt)
    c.execute(
        """INSERT INTO users(username, tenant_id, role, display_name, password_hash, salt, active, created_at)
           VALUES(?,?,?,?,?,?,1,?)""",
        (username, tenant_id, role, display_name or username,
         phash, salt.hex(), _now()),
    )


# --------------------------------------------------------------------------
# 业务 API
# --------------------------------------------------------------------------
def init_store() -> None:
    """显式初始化（server 启动时调用一次）。"""
    _ensure_init()


def authenticate(username: str, password: str) -> Optional[Principal]:
    """校验用户名/密码，成功返回 Principal，失败返回 None。"""
    _ensure_init()
    if not username or not password:
        return None
    c = _conn()
    try:
        row = c.execute(
            "SELECT username, tenant_id, role, display_name, password_hash, salt, active "
            "FROM users WHERE username = ?", (username,)
        ).fetchone()
    finally:
        c.close()
    if row is None or not row["active"]:
        return None
    salt = bytes.fromhex(row["salt"])
    if not hmac.compare_digest(row["password_hash"], _hash_password(password, salt)):
        return None
    return Principal(
        username=row["username"], tenant_id=row["tenant_id"],
        role=row["role"], display_name=row["display_name"],
    )


def create_user(
    username: str, password: str, role: str, tenant_id: str,
    display_name: str = "", actor: Optional[Principal] = None,
) -> UserRecord:
    """
    创建用户。需 ADMIN 权限，且只能建到自己所在租户。
    返回不含凭据的用户记录。

    这里过去写死 `actor.role != "admin"`，与 rbac.ROLE_PERMISSIONS 是两套规则；
    现改为统一走权限位判定，将来新增角色只需改真值表一处。
    """
    _ensure_init()
    if actor is None or not rbac.check_permission(actor.role, "ADMIN"):
        raise AuthError("仅管理员可创建用户（需 ADMIN 权限）", status=403)
    if role not in ROLES:
        raise AuthError(f"非法角色：{role}（允许 {', '.join(ROLES)}）", status=400)
    if not username or not password:
        raise AuthError("用户名与密码均不能为空", status=400)
    if len(password) < 8:
        raise AuthError("密码长度至少 8 位", status=400)
    # 强制建到操作者所在租户——这是租户边界的硬约束
    tenant_id = actor.tenant_id
    c = _conn()
    try:
        exists = c.execute(
            "SELECT 1 FROM users WHERE username = ?", (username,)
        ).fetchone()
        if exists:
            raise AuthError(f"用户已存在：{username}", status=409)
        _create_user_tx(c, username, tenant_id, role, password, display_name)
        c.commit()
    finally:
        c.close()
    return UserRecord(
        username=username, tenant_id=tenant_id, role=role,
        display_name=display_name or username, active=True,
    )


def get_user(username: str) -> Optional[UserRecord]:
    _ensure_init()
    c = _conn()
    try:
        row = c.execute(
            "SELECT username, tenant_id, role, display_name, active FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        c.close()
    if row is None:
        return None
    return UserRecord(
        username=row["username"], tenant_id=row["tenant_id"],
        role=row["role"], display_name=row["display_name"], active=bool(row["active"]),
    )


def list_users(tenant_id: str, actor: Optional[Principal] = None) -> List[UserRecord]:
    """
    列出某租户下的全部用户（含禁用），按创建时间、用户名排序。
    仅 admin 可调用；tenant_id 强制取操作者所在租户，避免越权看其他租户。
    """
    if actor is None or not rbac.check_permission(actor.role, "ADMIN"):
        raise AuthError("仅管理员可查看用户列表（需 ADMIN 权限）", status=403)
    _ensure_init()
    c = _conn()
    try:
        rows = c.execute(
            "SELECT username, tenant_id, role, display_name, active "
            "FROM users WHERE tenant_id = ? ORDER BY created_at ASC, username ASC",
            (actor.tenant_id,),
        ).fetchall()
    finally:
        c.close()
    return [
        UserRecord(
            username=r["username"], tenant_id=r["tenant_id"], role=r["role"],
            display_name=r["display_name"], active=bool(r["active"]),
        )
        for r in rows
    ]


def update_user(
    username: str, actor: Principal,
    role: Optional[str] = None, active: Optional[bool] = None,
) -> UserRecord:
    """
    修改用户角色 / 启用禁用状态。仅 admin 可操作，且**不能改自己**（避免锁死）。
    角色非法、用户不存在都会报错；role/active 可单独或同时传入。
    """
    if actor is None or not rbac.check_permission(actor.role, "ADMIN"):
        raise AuthError("仅管理员可管理用户（需 ADMIN 权限）", status=403)
    if not username:
        raise AuthError("用户名不能为空", status=400)
    if username == actor.username:
        raise AuthError("不能修改自己的角色或状态（避免锁死账号）", status=400)
    if role is not None and role not in ROLES:
        raise AuthError(f"非法角色：{role}（允许 {', '.join(ROLES)}）", status=400)
    _ensure_init()
    c = _conn()
    try:
        row = c.execute(
            "SELECT username FROM users WHERE username = ?", (username,)
        ).fetchone()
        if row is None:
            raise AuthError(f"用户不存在：{username}", status=404)
        if role is not None:
            c.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))
        if active is not None:
            c.execute(
                "UPDATE users SET active = ? WHERE username = ?",
                (1 if active else 0, username),
            )
        c.commit()
        row = c.execute(
            "SELECT username, tenant_id, role, display_name, active "
            "FROM users WHERE username = ?", (username,)
        ).fetchone()
    finally:
        c.close()
    return UserRecord(
        username=row["username"], tenant_id=row["tenant_id"], role=row["role"],
        display_name=row["display_name"], active=bool(row["active"]),
    )


def delete_user(username: str, actor: Principal) -> None:
    """
    删除用户。仅 admin 可操作，且**不能删自己**（避免锁死）。
    """
    if actor is None or not rbac.check_permission(actor.role, "ADMIN"):
        raise AuthError("仅管理员可删除用户（需 ADMIN 权限）", status=403)
    if not username:
        raise AuthError("用户名不能为空", status=400)
    if username == actor.username:
        raise AuthError("不能删除自己", status=400)
    _ensure_init()
    c = _conn()
    try:
        row = c.execute(
            "SELECT username FROM users WHERE username = ?", (username,)
        ).fetchone()
        if row is None:
            raise AuthError(f"用户不存在：{username}", status=404)
        # 若被删用户是某租户最后一个 admin，提示风险但不强制拦截（业务可自定义）。
        c.execute("DELETE FROM users WHERE username = ?", (username,))
        c.commit()
    finally:
        c.close()


# --------------------------------------------------------------------------
# 令牌签发 / 校验
# --------------------------------------------------------------------------
def issue_token(principal: Principal) -> str:
    """为已认证主体签发 JWT。"""
    return jwtmod.encode(
        principal.to_claims(),
        secret=config.AUTH_SECRET,
        algorithm=config.AUTH_JWT_ALG,
        expires_in=config.AUTH_ACCESS_TOKEN_EXPIRE_MIN * 60,
        issuer=config.AUTH_ISSUER,
        audience=config.AUTH_AUDIENCE,
    )


def verify_token(token: str) -> Principal:
    """校验令牌，成功返回 Principal；失败抛 AuthError（401）。"""
    try:
        claims = jwtmod.decode(
            token, secret=config.AUTH_SECRET, algorithm=config.AUTH_JWT_ALG,
            issuer=config.AUTH_ISSUER, audience=config.AUTH_AUDIENCE,
        )
    except jwtmod.JWTError as e:
        raise AuthError(f"令牌无效：{e}", status=401)
    sub = claims.get("sub")
    tenant_id = claims.get("tenant_id")
    role = claims.get("role")
    if not sub or not tenant_id or role not in ROLES:
        raise AuthError("令牌声明缺失或角色非法", status=401)
    return Principal(
        username=sub, tenant_id=tenant_id, role=role,
        display_name=claims.get("name", sub),
    )


def extract_bearer(auth_header: Optional[str]) -> Optional[str]:
    """从 Authorization 头抽取 Bearer 令牌。"""
    if not auth_header:
        return None
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() or None


def _anonymous_principal() -> Principal:
    """AUTH_ENABLED=0 时的匿名主体（与改造前行为一致）。"""
    return Principal(username="anonymous", tenant_id="default",
                     role="legal_staff", display_name="匿名用户")


def require_principal(headers) -> Principal:
    """
    从请求头解析并校验身份。
    headers：支持 dict 风格（self.headers / flask）或任意提供 .get("Authorization") 的对象。
    返回 Principal；AUTH_ENABLED=False 时返回匿名主体；否则无有效令牌抛 AuthError(401)。
    """
    if not config.AUTH_ENABLED:
        return _anonymous_principal()
    get = headers.get if hasattr(headers, "get") else lambda k, d=None: headers.get(k, d)
    token = extract_bearer(get("Authorization"))
    if not token:
        raise AuthError("缺少 Authorization: Bearer <token>", status=401)
    return verify_token(token)


def namespace_session(tenant_id: str, session_id: Optional[str]) -> str:
    """
    把客户端传入的 session_id 命名空间到租户，作为 LangGraph thread_id。
    用户只能传入 session_id 本身，tenant 前缀由服务端从令牌强制注入——
    因此无法越权访问其他租户的会话。
    """
    sid = (session_id or "").strip()
    if not sid:
        import uuid
        sid = "s-" + uuid.uuid4().hex[:12]
    # 若已经是本租户前缀（防御重复前缀），归一化
    prefix = f"{tenant_id}:"
    if sid.startswith(prefix):
        return sid
    return f"{prefix}{sid}"
