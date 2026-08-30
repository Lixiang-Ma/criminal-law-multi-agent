# -*- coding: utf-8 -*-
"""
L3 · 中文数字 ⇄ 阿拉伯数字归一化 + 法条引用解析

【为什么必须有这个模块】
  向量库 metadata 里 条号 存的是中文数字（"二百三十四"、"十七"），
  而用户/LLM 侧输入几乎都是 "第234条"。不做归一化，metadata 精确过滤会 100% 落空。

【设计要点】
  int → 中文 的写法存在多种变体（"一百一十七" vs "一百十七"），硬编码规则容易与数据不一致。
  因此本模块只把 中文 → int 作为【可信方向】，反向查找一律走 store 里由真实数据反推
  建立的 {int: 条号原文} 索引 —— 真值以语料为准，不以规则为准。
"""
from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

_CN_DIGIT: Dict[str, int] = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNIT: Dict[str, int] = {"十": 10, "百": 100, "千": 1000}

_DIGIT_CN = "零一二三四五六七八九"


def cn_to_int(s: str) -> Optional[int]:
    """
    中文数字 → 整数。支持 "一" / "十七" / "二十" / "一百二十" / "二百三十四" / "一百零一"。
    已经是阿拉伯数字的字符串也直接接受。无法解析返回 None。
    """
    if not s:
        return None
    s = s.strip()

    if s.isdigit():
        return int(s)

    total, section, last_digit = 0, 0, None
    for ch in s:
        if ch in _CN_DIGIT:
            last_digit = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            unit = _CN_UNIT[ch]
            # "十七" 这类省略前导一的写法
            if last_digit is None:
                last_digit = 1
            if unit == 1000:
                total += last_digit * unit
                section = 0
            else:
                section += last_digit * unit
            last_digit = None
        else:
            return None  # 出现非数字字符，判定为不可解析

    result = total + section + (last_digit or 0)
    return result if result > 0 else None


def int_to_cn(n: int) -> str:
    """
    整数 → 中文数字（1~999，覆盖刑法全部 452 条）。
    仅作为【兜底/展示】用途；精确匹配请优先使用 store 的数据反推索引。
    """
    if n <= 0:
        return ""
    if n < 10:
        return _DIGIT_CN[n]
    if n < 20:
        return "十" + (_DIGIT_CN[n % 10] if n % 10 else "")
    if n < 100:
        return _DIGIT_CN[n // 10] + "十" + (_DIGIT_CN[n % 10] if n % 10 else "")

    head = _DIGIT_CN[n // 100] + "百"
    rest = n % 100
    if rest == 0:
        return head
    if rest < 10:
        return head + "零" + _DIGIT_CN[rest]
    # 注意：百位之后的 10~19 必须写作 "一十X"（一百一十七），
    # 不能沿用独立数的 "十X" 写法（十七）。语料实测印证了这一点。
    if rest < 20:
        return head + "一十" + (_DIGIT_CN[rest % 10] if rest % 10 else "")
    return head + int_to_cn(rest)


# 变体：之一 ~ 之十
_VARIANT_RE = re.compile(r"之([一二三四五六七八九十百零〇\d]+)")
_NUM_RE = re.compile(r"(\d+)")
_CN_NUM_RE = re.compile(r"([零〇一二三四五六七八九十百千两]+)")


def parse_article_ref(ref: str) -> Tuple[Optional[int], str]:
    """
    解析法条引用，返回 (条号整数, 变体归一化字符串)。

    可识别："234" / "第234条" / "刑法第234条之一" / "第二百三十四条"
           / "二百三十四" / "234条之一" / "《刑法》第一百二十条之一"
    变体统一归一为 "之X"（X 为中文数字，与语料存储一致）；无变体返回 ""。
    """
    if not ref:
        return None, ""
    text = ref.strip()

    # 1) 先剥离变体，避免 "之一" 的 "一" 被误当作条号
    variant = ""
    m = _VARIANT_RE.search(text)
    if m:
        raw = m.group(1)
        v_int = cn_to_int(raw)
        variant = "之" + (int_to_cn(v_int) if v_int else raw)
        text = text[: m.start()] + text[m.end():]

    # 2) 去掉修饰词，只留数字部分
    text = re.sub(r"《?中华人民共和国刑法》?|《?刑法》?|第|条|款|项", "", text).strip()

    # 3) 阿拉伯数字优先
    m = _NUM_RE.search(text)
    if m:
        return int(m.group(1)), variant

    # 4) 中文数字
    m = _CN_NUM_RE.search(text)
    if m:
        return cn_to_int(m.group(1)), variant

    return None, variant
