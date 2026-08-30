# -*- coding: utf-8 -*-
"""加载并归一化 JuDGE 判决书基准（默认 all.json 高质量子集）。

归一化规则（与简历短板分析一致）：
  - Law Articles 为阿拉伯数字条号；仅保留 1~452（即现行刑法正文范围），
    越界码（>452，指向刑诉法/其他法或异源编码）直接丢弃——全量集有 0.13%
    此类噪声，all.json 子集已天然干净。
  - Crime Type 为罪名列表，转 set 用于多标签评测。
"""
from __future__ import annotations

import json
import os
from typing import Dict, List, Optional

import config

ART_MIN, ART_MAX = 1, 452  # 现行刑法正文条号范围


def _load_raw(path: str) -> List[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        # 兼容未来可能的 {meta, cases} 结构
        data = data.get("cases", list(data.values()))
    return list(data)


def load_judge(
    path: Optional[str] = None,
    limit: Optional[int] = None,
    require_articles: bool = False,
) -> List[Dict]:
    """
    返回评测用例列表，每条：
      case_id, fact, gold_articles(set[int]), gold_crimes(set[str]),
      sentence, fine
    require_articles=True 时过滤掉无可用 gold 法条的用例（检索评测用）。
    """
    path = config.resolve_path(path or "data/raw/all.json")
    raw = _load_raw(path)
    out: List[Dict] = []
    for rec in raw:
        if limit is not None and len(out) >= limit:
            break
        arts = rec.get("Law Articles") or []
        gold_articles: set = set()
        for a in arts:
            if a is None:
                continue
            s = str(a).strip()
            if s.isdigit():
                n = int(s)
                if ART_MIN <= n <= ART_MAX:
                    gold_articles.add(n)
        crimes = set(rec.get("Crime Type") or [])
        case = {
            "case_id": rec.get("CaseId"),
            "fact": (rec.get("Fact") or "").strip(),
            "gold_articles": gold_articles,
            "gold_crimes": crimes,
            "sentence": rec.get("Sentence"),
            "fine": rec.get("Fine"),
        }
        if require_articles and not (case["fact"] and gold_articles):
            continue
        if not case["fact"]:
            continue
        out.append(case)
    return out


def corpus_stats(path: Optional[str] = None) -> Dict[str, int]:
    """快速统计：总条数、含越界法条的条数（仅全量集有意义）。"""
    path = config.resolve_path(path or "data/raw/all.json")
    raw = _load_raw(path)
    total = len(raw)
    over = 0
    for rec in raw:
        for a in (rec.get("Law Articles") or []):
            if a is not None and str(a).strip().isdigit() and int(a) > ART_MAX:
                over += 1
                break
    return {"total": total, "records_with_out_of_range_article": over}
