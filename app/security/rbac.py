# -*- coding: utf-8 -*-
"""
安全合规 · RBAC 权限真值表（全系统唯一来源）

为什么单独成模块：权限规则原先散在三处 ——
  · mcp_server/infra.py 有一张 ROLE_PERMISSIONS 表（只管工具层）
  · security/auth.py 里硬编码 `actor.role != "admin"`（管建号）
  · api/server.py 的写接口压根没判角色（管案件/导出）
三处各说各话，就必然出现"表里定义了 WRITE，但没有任何地方检查 WRITE"的空转状态。
现在统一收敛到本模块，三层共用同一份判定逻辑。

权限位：
  READ   查询法条、检索类案、查看案件与报告
  WRITE  产生或修改业务数据：新建/更新/归档案件、保存报告、生成法律文书、导出 docx
  AUDIT  查看审计日志、调用审计类能力
  ADMIN  用户与租户管理（建号、改角色）

角色与真实律所/法务部职责对齐：
  admin        系统管理员，全权限
  lawyer       律师，可出具正式文书、管理案件
  auditor      合规审计员，只读 + 审计，不得改动业务数据
  legal_staff  法务专员（默认角色），仅咨询与检索
"""
from __future__ import annotations

from typing import Optional, Set

import config

__all__ = [
    "ROLE_PERMISSIONS", "ALL_PERMISSIONS", "ROLE_LABELS",
    "permissions_of", "check_permission", "check_any", "review_permissions",
    "describe_role",
]

ROLE_PERMISSIONS = {
    "admin": {"READ", "WRITE", "AUDIT", "ADMIN"},
    "lawyer": {"READ", "WRITE"},
    "auditor": {"READ", "AUDIT"},
    "legal_staff": {"READ"},
}

ALL_PERMISSIONS = ("READ", "WRITE", "AUDIT", "ADMIN")

# 前端展示用的中文名（避免前端再维护一份映射而漂移）
ROLE_LABELS = {
    "admin": "系统管理员",
    "lawyer": "律师",
    "auditor": "合规审计员",
    "legal_staff": "法务专员",
}


def permissions_of(role: Optional[str]) -> Set[str]:
    """
    返回角色实际拥有的权限集合。

    匿名（role 为空）的处理由 config.RBAC_ALLOW_ANONYMOUS_READ 决定：
      False（默认，生产）→ 空集，任何能力都不放行；
      True （本地 CLI / 单测）→ {"READ"}。
    未知角色一律空集（fail-closed），不做任何"猜测性放行"。
    """
    if not role:
        return {"READ"} if getattr(config, "RBAC_ALLOW_ANONYMOUS_READ", False) else set()
    return set(ROLE_PERMISSIONS.get(role, set()))


def check_permission(role: Optional[str], required: str) -> bool:
    """
    判定 role 是否具备 required 权限。

    历史写法是 `if not role: return required == "READ"` —— 不传身份就白拿 READ。
    由于当时所有工具都标 READ，等价于"关闭 RBAC"。现在匿名默认零权限，
    调用方必须一路把真实 role 传下来。
    """
    return required in permissions_of(role)


def check_any(role: Optional[str], required) -> bool:
    """具备其中任意一个权限即放行（用于"多种身份都能做"的操作，如人工复核）。"""
    perms = permissions_of(role)
    return any(r in perms for r in (required or ()))


def review_permissions() -> tuple:
    """
    可执行人工复核（HITL 审批）的权限位。

    复核意味着为一份法律意见"背书放行"，因此必须是能出具文书的律师（WRITE）
    或合规审计员（AUDIT）；法务专员（legal_staff，仅 READ）只能看，不能批。
    """
    raw = getattr(config, "RBAC_REVIEW_PERMISSIONS", ("WRITE", "AUDIT"))
    if isinstance(raw, str):
        raw = tuple(p.strip().upper() for p in raw.split(",") if p.strip())
    return tuple(raw)


def describe_role(role: Optional[str]) -> dict:
    """给接口层用的角色描述（/auth/me 返回给前端，用于按权限灰化按钮）。"""
    perms = permissions_of(role)
    return {
        "role": role or "anonymous",
        "role_label": ROLE_LABELS.get(role or "", "未登录"),
        "permissions": sorted(perms),
        "can_read": "READ" in perms,
        "can_write": "WRITE" in perms,
        "can_audit": "AUDIT" in perms,
        "can_admin": "ADMIN" in perms,
        # 便于前端直接判断"是否能出文书"，避免前端复刻权限规则
        "can_draft": getattr(config, "RBAC_DRAFTING_PERMISSION", "WRITE") in perms,
        # 是否能对"待人工复核"的结论做审批（approve / revise / reject）
        "can_review": any(p in perms for p in review_permissions()),
    }
