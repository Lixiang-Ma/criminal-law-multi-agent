# -*- coding: utf-8 -*-
"""
诊断脚本：显存占满是否让重排从 ~3s 跳到 ~27s（验证用，非交付件）。

背景：客户端验收期间，服务进程里的类案/法条检索每次稳定约 27 秒（重排一步）；
单独进程里同样的重排只要 3.2 秒。本机 GPU 只有 4GB，同时还挂着其他进程。
本脚本在加载完两个模型后逐块（每块 200MB）占满显存，每加一块测一次重排耗时，
直到申请失败为止——看耗时在哪一块开始跳变。

用法：
    .venv/Scripts/python.exe -u tests/diag_rerank_vram_pressure.py
"""
import time

import torch

from app.rag import case_retriever as C
from app.rag import embedder, reranker as R

facts = [r["fact"] for r in C.get_case_records()[:15]]
q = "公司业务员伪造公章对外签订合同骗取对方当事人财物"
embedder.encode_query(q)      # 与服务一致：嵌入模型先加载
m = R.get_reranker()


def timed(tag):
    t = time.perf_counter()
    try:
        m.predict([[q, x] for x in facts])
        print("%-34s %6.1fs" % (tag, time.perf_counter() - t), flush=True)
        return True
    except Exception as e:
        print("%-34s 失败 %s: %s" % (tag, type(e).__name__, str(e)[:90]), flush=True)
        return False


def vram():
    free, total = torch.cuda.mem_get_info()
    return free / 1e6, total / 1e6


free, total = vram()
print("模型加载后: 空闲 %.0f MB / 总量 %.0f MB" % (free, total), flush=True)
timed("baseline")

bal = []
STEP = 200 * 1024 * 1024
for i in range(1, 25):
    try:
        bal.append(torch.empty(STEP, dtype=torch.uint8, device="cuda"))
    except Exception as e:
        print("第 %d 块申请失败（已占 %d MB）: %s %s" % (i, (i - 1) * 200, type(e).__name__, str(e)[:90]), flush=True)
        break
    free, _ = vram()
    if not timed("已额外占 %4d MB（空闲 %4.0f MB）" % (i * 200, free)):
        break

del bal
torch.cuda.empty_cache()
free, _ = vram()
print("释放后空闲 %.0f MB" % free, flush=True)
timed("after release")
