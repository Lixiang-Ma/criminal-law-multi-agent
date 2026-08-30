# -*- coding: utf-8 -*-
"""量化评测台：用 JuDGE 判决书基准（all.json）衡量系统真实表现。

子模块：
  metrics.py      检索/分类指标
  dataset.py      加载并归一化 all.json
  retrieval_eval.py  法条推荐召回评测（复用生产 hybrid_search，离线可跑）
  charge_eval.py     罪名/量刑预测评测（LLM，需 DEEPSEEK_API_KEY）
  run_eval.py        CLI 入口，产出 JSON + Markdown 报告
"""
from app.eval import metrics, dataset, retrieval_eval, charge_eval  # noqa: F401
