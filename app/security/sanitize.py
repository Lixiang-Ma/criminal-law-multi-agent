# -*- coding: utf-8 -*-
"""
安全合规 · 输入/日志脱敏

问题背景：
  用户咨询里可能夹带手机号、身份证号、银行卡号、邮箱等个人隐私数据。
  这些数据的两种危险落点必须堵住：
    1) 日志 / 审计：明文落盘 → 一旦日志泄露即隐私泄露（合规红线）；
    2) 向量库：用户原始问题若被当成文档入库 → 隐私进入检索语料，被后续请求召回。

  本模块提供统一的脱敏原语，供日志层（observability）与接口层（api）复用。
  设计原则：**宁可少匹配，不可错杀**——脱敏模式都加了边界/结构约束，
  避免把法条编号、金额、年份等正常数字误伤成“银行卡号”。

对外 API：
  redact_pii(text)            -> (clean_text, findings)   纯函数，不读 config
  sanitize_for_log(text)     -> str                       截断 + 脱敏，供日志落盘
  safe_for_embedding(text)   -> str                       脱敏（入库前对 query 去隐私）
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

# --------------------------------------------------------------------------
# 脱敏模式（均带边界/结构约束，降低误伤）
# --------------------------------------------------------------------------
# 手机号：1[3-9] 开头共 11 位
_RE_PHONE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")

# 身份证：18 位（含校验位 X）或 15 位。18 位要求含合法出生日期片段，避免误伤普通长数字。
_RE_ID18 = re.compile(
    r"(?<!\d)(\d{6}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)"
)
_RE_ID15 = re.compile(r"(?<!\d)(\d{15})(?!\d)")

# 银行卡：16~19 位纯数字，3~6 开头（Visa/Master/银联等BIN段），前后非数字。
_RE_BANK = re.compile(r"(?<!\d)([3-6]\d{15,18})(?!\d)")

# 邮箱
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# 姓名+证件：出现“身份证/身份证号/证件号”等关键词后跟随的 15~18 位数字串
_RE_NAME_ID = re.compile(
    r"(身份证号?|证件号|护照号?)[：:\s]*([A-Za-z0-9]\d{5,18}[A-Za-z0-9]?)"
)

_MASK = "***"


def redact_pii(
    text: str,
    patterns: Optional[List[Tuple[str, "re.Pattern"]]] = None,
) -> Tuple[str, List[str]]:
    """
    对文本做隐私脱敏，返回 (脱敏后文本, 命中的隐私类型列表)。

    默认开启全部模式；也可传入自定义 (类型名, 编译后正则) 列表做最小集脱敏。
    """
    if not text:
        return text, []

    specs: List[Tuple[str, "re.Pattern"]] = patterns or [
        ("phone", _RE_PHONE),
        ("id_card", _RE_ID18),
        ("id_card", _RE_ID15),
        ("bank_card", _RE_BANK),
        ("email", _RE_EMAIL),
        ("name_id", _RE_NAME_ID),
    ]

    clean = text
    findings: List[str] = []
    for kind, rx in specs:
        for m in rx.finditer(clean):
            # 关键词类（name_id）命中第二组才是隐私值
            value = m.group(2) if rx is _RE_NAME_ID and m.lastindex and m.lastindex >= 2 else m.group(0)
            findings.append(f"{kind}:{value[:3]}{'*' * min(6, len(value) - 3)}")
        clean = rx.sub(lambda mm: _mask_match(mm, rx), clean)
    return clean, findings


def _mask_match(m: "re.Match", rx: "re.Pattern") -> str:
    """保留前缀关键词（如‘身份证号：’），仅对隐私值打码。"""
    if rx is _RE_NAME_ID and m.lastindex and m.lastindex >= 2:
        return f"{m.group(1)}：{_MASK}"
    return _MASK


def sanitize_for_log(text: str, max_preview: int = 120, enabled: bool = True) -> str:
    """
    日志落盘前处理：先按 max_preview 截断（避免长文本占满日志），
    再对残留隐私做脱敏。enabled=False 时仅截断、不做脱敏（仅用于关闭脱敏的场景）。
    """
    if not text:
        return ""
    if len(text) > max_preview:
        text = text[:max_preview] + "…"
    if not enabled:
        return text
    clean, _ = redact_pii(text)
    return clean


def safe_for_embedding(text: str, enabled: bool = True) -> str:
    """
    入库 / 检索前置脱敏。当前平台用户 query 仅作为检索 query（不入库为文档），
    但为防御“误把对话历史写进向量库”，在接口层对 query / history 统一过一遍脱敏。
    enabled=False 则原样返回。
    """
    if not text or not enabled:
        return text
    clean, _ = redact_pii(text)
    return clean
