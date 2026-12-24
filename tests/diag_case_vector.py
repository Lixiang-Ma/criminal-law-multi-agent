# -*- coding: utf-8 -*-
"""
诊断脚本：在外部进程里跑一次真实的类案检索，确认向量一路可用（只读，验证用）。

用法：
    .venv/Scripts/python.exe tests/diag_case_vector.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.rag import case_retriever as C  # noqa: E402

Q = "公司业务员伪造公章对外签订合同骗取对方货款"

r = C.hybrid_search_cases(Q, top_k=3, use_rerank=False)
print("query      :", Q)
print("degraded   :", r["degraded"])
print("sources    :", [i["match_source"] for i in r["items"]])
print("vector_ms  :", r["timings_ms"].get("vector_ms"))
print("vector_ok  :", any(i["match_source"] in ("vector", "hybrid") for i in r["items"])
                    and "vector_recall_failed" not in r["degraded"])
for i in r["items"]:
    print("  %d %-7s %s  vec=%s" % (i["rank"], i["match_source"], i.get("crime_type"), i["scores"]["vector"]))
