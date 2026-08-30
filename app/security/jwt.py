# -*- coding: utf-8 -*-
"""
安全合规 · 零依赖 JWT（HS256，RFC 7519）

为什么自己实现而不是引第三方：
  本项目接口层刻意保持「零依赖」（仅用 Python 标准库），为不破坏这一原则，
  这里用 hmac / hashlib / base64 / json 实现最小可用的 HS256 JWT 编解码与校验。
  若未来引入 PyJWT，只需把本模块替换为对它的薄封装即可，调用方无感。

安全要点：
  · 签名用 HMAC-SHA256，密钥来自 config.AUTH_SECRET（环境变量优先，否则自动持久化）。
  · 校验顺序：结构 → 签名（恒定时间比较，防时序侧信道）→ 头部 alg 白名单
            → exp / nbf / iss / aud，任一不通过即拒绝。
  · 不信任未校验的 payload：先验证签名再解析声明。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional

_SUPPORTED = ("HS256",)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _sign(header_b64: str, payload_b64: str, secret: str) -> str:
    msg = f"{header_b64}.{payload_b64}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).digest()
    return _b64url_encode(sig)


class JWTError(Exception):
    """令牌不合法 / 已过期 / 校验失败。"""


def encode(
    payload: Dict[str, Any],
    secret: str,
    algorithm: str = "HS256",
    expires_in: int = 3600,
    issuer: Optional[str] = None,
    audience: Optional[str] = None,
) -> str:
    """
    签发 JWT（HS256）。自动注入 iat，并依据 expires_in 注入 exp。
    """
    if algorithm not in _SUPPORTED:
        raise JWTError(f"不支持的算法：{algorithm}")
    now = int(time.time())
    claims: Dict[str, Any] = dict(payload)
    claims["iat"] = now
    claims["exp"] = now + int(expires_in)
    if issuer:
        claims["iss"] = issuer
    if audience:
        claims["aud"] = audience

    header = {"alg": algorithm, "typ": "JWT"}
    h = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    s = _sign(h, p, secret)
    return f"{h}.{p}.{s}"


def decode(
    token: str,
    secret: str,
    algorithm: str = "HS256",
    issuer: Optional[str] = None,
    audience: Optional[str] = None,
    leeway: int = 0,
) -> Dict[str, Any]:
    """
    校验并解析 JWT，返回声明 dict。任何安全校验失败抛 JWTError。
    """
    if not token or token.count(".") != 2:
        raise JWTError("令牌格式非法")
    try:
        h, p, s = token.split(".")
    except ValueError:
        raise JWTError("令牌格式非法")

    # 1) 签名校验（恒定时间比较，防时序侧信道）
    expected = _sign(h, p, secret)
    if not hmac.compare_digest(expected, s):
        raise JWTError("签名校验失败")

    # 2) 头 alg 白名单（防 alg 混淆攻击）
    try:
        header = json.loads(_b64url_decode(h))
    except Exception as e:  # noqa: BLE001
        raise JWTError(f"头部解析失败：{e}")
    if header.get("alg") != algorithm or algorithm not in _SUPPORTED:
        raise JWTError("算法不被允许")

    # 3) 解析 payload
    try:
        claims = json.loads(_b64url_decode(p))
    except Exception as e:  # noqa: BLE001
        raise JWTError(f"载荷解析失败：{e}")

    # 4) 时间窗与受众校验
    now = int(time.time())
    exp = claims.get("exp")
    if exp is not None and now > exp + leeway:
        raise JWTError("令牌已过期")
    nbf = claims.get("nbf")
    if nbf is not None and now < nbf - leeway:
        raise JWTError("令牌尚未生效")
    if issuer and claims.get("iss") != issuer:
        raise JWTError("签发方不匹配")
    if audience:
        aud = claims.get("aud")
        if isinstance(aud, list):
            if audience not in aud:
                raise JWTError("受众不匹配")
        elif aud != audience:
            raise JWTError("受众不匹配")
    return claims
