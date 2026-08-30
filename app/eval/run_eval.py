# -*- coding: utf-8 -*-
"""
评测台 CLI：把系统真实表现量化成可复跑、可归档的报告。

用法：
  # 法条推荐召回评测（离线，推荐先跑这个）
  python -m app.eval.run_eval --eval retrieval --limit 300 --top-k 10

  # 罪名预测评测（需 DEEPSEEK_API_KEY）
  python -m app.eval.run_eval --eval charge --limit 50

  # 全跑
  python -m app.eval.run_eval --eval all --limit 200

报告输出到 --out-dir（默认 eval_results/）：eval_report.json + eval_report.md
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from typing import Dict

import config


def _md_report(results: Dict, meta: Dict) -> str:
    lines = ["# 量化评测报告", ""]
    lines.append(f"- 生成时间：{meta['generated_at']}")
    lines.append(f"- 环境：APP_ENV={meta['app_env']} | 检索 top_k={meta['top_k']}"
                  f"{' | 含交叉编码器重排' if any(r.get('use_rerank') for r in results.values()) else ' | 轻量模式(向量+BM25+RRF，未重排)'}")
    lines.append(f"- 数据源：{meta['data_source']}（高质量子集）")
    lines.append("")
    for name, r in results.items():
        lines.append(f"## {name}")
        lines.append("")
        if r.get("skipped"):
            lines.append(f"> 已跳过：{r.get('reason')}")
            lines.append("")
            continue
        m = r.get("metrics", {})
        lines.append(f"- 用例数：**{r.get('n_cases')}** | 耗时 {r.get('elapsed_sec')}s")
        if "avg_latency_ms" in r:
            lines.append(
                f"- 平均检索延迟：{r['avg_latency_ms']} ms（P95 {r['p95_latency_ms']} ms）"
            )
        if r.get("empty_retrieval"):
            lines.append(f"- 空检索条数：{r['empty_retrieval']}")
        if r.get("degraded_counts"):
            lines.append(f"- 降级统计：{r['degraded_counts']}")
        lines.append("")
        # 指标表
        if name == "法条推荐召回评测":
            lines.append("| 指标 | 值 |")
            lines.append("| --- | --- |")
            for k in ("recall@1", "recall@3", "recall@5", "recall@10",
                      "precision@1", "precision@5", "mrr@10", "ndcg@10"):
                if k in m:
                    lines.append(f"| {k} | {m[k]:.4f} |")
        else:
            lines.append("| 指标 | 值 |")
            lines.append("| --- | --- |")
            for k in ("exact_match", "micro_precision", "micro_recall",
                      "micro_f1", "macro_f1"):
                if k in m:
                    lines.append(f"| {k} | {m[k]:.4f} |")
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("**方法说明**：法条推荐评测复用生产 `hybrid_search`"
                 "（向量+BM25+RRF+交叉编码器重排），gold 为 `all.json` 的"
                 "`Law Articles`（已过滤 >452 的越界码，仅保留现行刑法 1–452）。")
    lines.append("**已知局限**：历史判决引用的法条内容可能对应旧版刑法"
                 "（修正案十一/十二），对被动刀条文存在内容版本漂移，"
                 "评测召回的是现行条文号，与当年适用文字可能有差异。")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="JuDGE 量化评测台")
    ap.add_argument("--eval", choices=["retrieval", "charge", "all"], default="retrieval")
    ap.add_argument("--limit", type=int, default=300, help="评测用例上限")
    ap.add_argument("--top-k", type=int, default=10, help="检索召回条数")
    ap.add_argument("--ks", type=int, nargs="+", default=[1, 3, 5, 10])
    ap.add_argument("--no-rerank", action="store_true",
                    help="关闭交叉编码器重排（仅向量+BM25+RRF），轻量、省内存，"
                         "适合大样本快速评测；生产配置请用默认 rerank-on。")
    ap.add_argument("--data-path", default=None, help="自定义评测集路径")
    ap.add_argument("--out-dir", default="data/eval")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    results: Dict[str, Dict] = {}

    if args.eval in ("retrieval", "all"):
        from app.eval import retrieval_eval

        print(f"[retrieval] 运行法条推荐召回评测（limit={args.limit}, top_k={args.top_k}"
              f"{' [no-rerank]' if args.no_rerank else ''}）...")
        results["法条推荐召回评测"] = retrieval_eval.run(
            limit=args.limit, top_k=args.top_k, ks=tuple(args.ks),
            data_path=args.data_path, use_rerank=not args.no_rerank,
        )
        print("  指标：", {k: round(v, 4) for k, v in results["法条推荐召回评测"]["metrics"].items()})

    if args.eval in ("charge", "all"):
        from app.eval import charge_eval

        print(f"[charge] 运行罪名预测评测（limit={args.limit}）...")
        r = charge_eval.run(limit=args.limit, data_path=args.data_path)
        results["罪名预测评测"] = r
        if r.get("skipped"):
            print("  跳过：", r.get("reason"))
        else:
            print("  指标：", {k: round(v, 4) for k, v in r["metrics"].items()})

    meta = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "app_env": config.APP_ENV,
        "top_k": args.top_k,
        "data_source": args.data_path or "data/raw/all.json",
    }
    report = {"meta": meta, "results": results}
    json_path = os.path.join(args.out_dir, "eval_report.json")
    md_path = os.path.join(args.out_dir, "eval_report.md")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(_md_report(results, meta))
    print(f"\n报告已写出：\n  {json_path}\n  {md_path}")


if __name__ == "__main__":
    main()
