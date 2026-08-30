# -*- coding: utf-8 -*-
"""
罪名预测评测（可选，需 DEEPSEEK_API_KEY）。

对每条判决的 Fact，让 LLM 预测涉嫌罪名集合，与 gold Crime Type 计算
精确匹配率 / micro-F1 / macro-F1。属于「判决预测 (LJP)」任务的量化闭环。

无密钥时自动跳过，绝不产出假数字。
"""
from __future__ import annotations

import logging
import time
from typing import Dict, List, Set

import config
from app.eval import dataset, metrics
from app.graph import llm

logger = logging.getLogger("eval.charge")

SYSTEM_PROMPT = (
    "你是中国刑事法律领域的资深助手。给定一段刑事案件事实，"
    "请判断被告人涉嫌的罪名（可多个）。仅依据事实中清楚表述的行为定性，"
    "不要臆测。只输出 JSON：{\"charges\": [\"罪名1\", \"罪名2\"]}。"
)


def _predict_charges(fact: str) -> Set[str]:
    try:
        data, _ = llm.chat_json(
            SYSTEM_PROMPT,
            f"案件事实：\n{fact}\n\n请输出 JSON。",
            tag="charge_eval",
            required_keys=["charges"],
        )
        charges = data.get("charges") or []
        return {str(c).strip() for c in charges if c}
    except Exception as e:  # noqa: BLE001
        logger.warning("罪名预测失败：%s", e)
        return set()


def run(limit: int = 50, data_path: str = None) -> Dict:
    if not config.DEEPSEEK_API_KEY and not config.LLM_MOCK:
        return {
            "task": "charge_prediction",
            "skipped": True,
            "reason": "未配置 DEEPSEEK_API_KEY（且未开启 LLM_MOCK），跳过以避假数字。",
        }

    t0 = time.perf_counter()
    cases = dataset.load_judge(path=data_path, limit=limit)
    cases = [c for c in cases if c["gold_crimes"]]
    preds: List[Set[str]] = []
    golds: List[Set[str]] = []
    for c in cases:
        preds.append(_predict_charges(c["fact"]))
        golds.append(c["gold_crimes"])

    m = metrics.multilabel_metrics(preds, golds)
    mf1 = metrics.macro_f1(preds, golds)
    m["macro_f1"] = mf1
    return {
        "task": "charge_prediction",
        "data_source": data_path or "data/raw/all.json",
        "n_cases": len(cases),
        "metrics": m,
        "elapsed_sec": round(time.perf_counter() - t0, 1),
    }
