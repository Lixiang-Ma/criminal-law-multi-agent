# -*- coding: utf-8 -*-
"""
安全合规 · 输出内容护栏

问题背景：
  即使 Agent 提示词里写了“禁止编造、不越权、不提供违法操作指引”，
  模型仍可能在极端情形下输出可被理解为“教唆违法犯罪 / 规避法律监管”的内容。
  提示词是软约束，这里提供一道【程序化硬护栏】作为纵深防御的最后一道闸。

机制：
  - 预置高敏短语黑名单 OUTPUT_GUARD_DENYLIST（config 可调、可扩展）。
  - 对 final_answer 做子串匹配（中文无需分词，子串即可覆盖）。
  - 命中即判定不通过，由调用方把答案替换为安全拒绝语 OUTPUT_GUARD_REFUSE，
    同时把命中项记入审计日志（observability）便于事后复盘。

对外 API：
  check_output(text) -> (allowed: bool, hits: list)
  guard(text)        -> (final_text, blocked: bool, hits: list)   # 内部已读 config 开关
"""
from __future__ import annotations

import config


def check_output(text: str, denylist: list = None) -> tuple[bool, list]:
    """
    检查一段输出是否命中违规模式。
    返回 (是否允许输出, 命中短语列表)。空文本视为允许。
    """
    if not text:
        return True, []
    denylist = denylist if denylist is not None else config.OUTPUT_GUARD_DENYLIST
    hits = [phrase for phrase in denylist if phrase and phrase in text]
    return (len(hits) == 0), hits


def guard(text: str) -> tuple[str, bool, list]:
    """
    护栏主入口。内部读取 config.OUTPUT_GUARD_ENABLED：
      - 关闭 → 原样返回 (text, False, [])
      - 开启且命中 → 返回 (安全拒绝语, True, hits)
      - 开启且未命中 → 返回 (text, False, [])

    调用方（runner）只管拿返回值当最终答案，无需关心开关状态。
    """
    if not config.OUTPUT_GUARD_ENABLED:
        return text, False, []
    allowed, hits = check_output(text)
    if allowed:
        return text, False, []
    return config.OUTPUT_GUARD_REFUSE, True, hits
