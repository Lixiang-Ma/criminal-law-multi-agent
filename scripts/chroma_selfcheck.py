# -*- coding: utf-8 -*-
"""建库后的新进程自检：重新打开集合，确认下次启动能加载、能检索。

为什么需要它：向 Chroma 写入的过程本身不会报错。库目录路径含非 ASCII 字符时，
HNSW 数据文件写不出来（详见 config._resolve_chroma_dir），写入方内存里一切正常，
要到下次启动加载时才报 "Error loading hnsw index"。因此建库脚本结束前必须在
另一个进程里把集合重新打开一次——同一进程内的集合对象已在内存中，掩盖了加载失败。

用法：
    from chroma_selfcheck import verify_collection
    res = verify_collection(chroma_dir, collection_name, sample_id, expect_count)
    if not res["ok"]:
        raise SystemExit(res["message"])
"""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, Dict, Optional

# 自检在子进程里执行：只依赖 chromadb，不 import config，路径全部由参数传入。
_PROBE = r'''
import json, os, pickle, sys
import chromadb

d, name, sid = sys.argv[1], sys.argv[2], sys.argv[3]
out = {"ok": False}
try:
    client = chromadb.PersistentClient(path=d)
    col = client.get_collection(name)
    out["count"] = col.count()
    emb = col.get(ids=[sid], include=["embeddings"])["embeddings"][0]
    r = col.query(query_embeddings=[list(emb)], n_results=3, include=["distances"])
    ids, dists = r["ids"][0], r["distances"][0]
    out["sample_id"] = sid
    out["sample_rank"] = ids.index(sid) + 1 if sid in ids else None
    out["sample_distance"] = float(dists[ids.index(sid)]) if sid in ids else None
    # 落盘签名：元数据已写、向量数据文件缺失 —— 下次启动必然加载失败。
    # 正常落盘时两者同时写出（元数据在数据文件之后），小集合两者都不写、从日志重放。
    broken = []
    for seg in os.listdir(d):
        mp = os.path.join(d, seg, "index_metadata.pickle")
        if not os.path.isfile(mp):
            continue
        try:
            with open(mp, "rb") as f:
                meta = pickle.load(f)
            n = len(meta["id_to_label"] if isinstance(meta, dict) else meta.id_to_label)
        except Exception:
            n = -1
        if n > 0 and not os.path.isfile(os.path.join(d, seg, "data_level0.bin")):
            broken.append(seg)
    out["segments_missing_data_files"] = broken
    out["ok"] = out["sample_rank"] == 1 and not broken
except Exception as e:
    out["error"] = "%s: %s" % (type(e).__name__, e)
print(json.dumps(out, ensure_ascii=False))
'''


def verify_collection(
    chroma_dir: str,
    collection: str,
    sample_id: str,
    expect_count: Optional[int] = None,
) -> Dict[str, Any]:
    """在新进程里重新打开集合做自检。返回 {"ok": bool, "message": str, ...}。"""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PROBE, chroma_dir, collection, sample_id],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
    except Exception as e:
        return {"ok": False, "message": f"自检子进程未能运行：{type(e).__name__}: {e}"}

    line = (proc.stdout or "").strip().splitlines()
    res: Dict[str, Any] = {}
    for ln in reversed(line):
        if ln.startswith("{"):
            try:
                res = json.loads(ln)
                break
            except ValueError:
                pass
    if not res:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        return {
            "ok": False,
            "message": "自检子进程没有返回结果（exit=%s）：%s" % (proc.returncode, " | ".join(tail)),
        }

    problems = []
    if res.get("error"):
        problems.append(res["error"])
    if res.get("segments_missing_data_files"):
        problems.append(
            "HNSW 数据文件缺失（段 %s）——库目录必须只含 ASCII 字符，当前为 %s"
            % (", ".join(s[:8] for s in res["segments_missing_data_files"]), chroma_dir)
        )
    if res.get("sample_rank") != 1:
        problems.append("样本 %s 未能查回自身（rank=%s）" % (sample_id, res.get("sample_rank")))
    if expect_count is not None and res.get("count") != expect_count:
        problems.append("条数不符：写入 %s，新进程读到 %s" % (expect_count, res.get("count")))

    res["ok"] = not problems
    res["message"] = "；".join(problems) if problems else ""
    return res
