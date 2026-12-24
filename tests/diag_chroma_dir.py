# -*- coding: utf-8 -*-
"""
诊断脚本：打印向量库目录的解析结果、目录是否存在、其中有哪些集合（只读，验证用）。

用途：确认"同一份 config.py 在不同进程里解析到的库是不是同一份数据"。
只读，不修改任何文件。

用法：
    .venv/Scripts/python.exe tests/diag_chroma_dir.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config


def main() -> int:
    d = config.resolve_path(config.CHROMA_DIR)
    print("python      :", sys.executable)
    print("config.py   :", config.__file__)
    print("BASE_DIR    :", config.BASE_DIR)
    print("LOCALAPPDATA:", os.environ.get("LOCALAPPDATA"))
    print("CHROMA_DIR  :", d)
    print("realpath    :", os.path.realpath(d))
    print("目录存在    :", os.path.isdir(d))
    if os.path.isdir(d):
        print("目录内容    :", sorted(os.listdir(d)))
    old = config.CHROMA_DIR_DEFAULT
    print("旧目录      :", old, "存在:", os.path.isdir(old))
    try:
        import chromadb

        c = chromadb.PersistentClient(path=d)
        cols = c.list_collections()
        print("集合        :", [(x.name, c.get_collection(x.name).count()) for x in cols])
    except Exception as e:
        print("打开库失败  :", type(e).__name__, e)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
