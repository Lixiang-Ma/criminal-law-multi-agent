# -*- coding: utf-8 -*-
"""
把 data/processed/criminal_law_chunks.jsonl 的 507 条法条分片写入 config.CHROMA_DIR 下的向量库（替代裸 FAISS 文件）。

- 用 config.EMBED_MODEL（bge-base-zh-v1.5）编码，向量已归一化；
- Chroma 集合采用 cosine 距离空间，便于直接比较相似度；
- 每条原文 + 层级元数据（编/章/节/条号/层级路径）一并存为 document + metadata。

用法：python build_chroma.py
"""
import json
import chromadb
from sentence_transformers import SentenceTransformer

import config
from config import EMBED_MODEL, CHUNKS_PATH, CHROMA_DIR, COLLECTION


def main():
    print(f"[1/4] 加载 embedding 模型 {EMBED_MODEL} ...")
    model = SentenceTransformer(config.resolve_path(EMBED_MODEL))
    model.max_seq_length = 512

    print(f"[2/4] 读取分片 {CHUNKS_PATH} ...")
    chunks = []
    with open(CHUNKS_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                chunks.append(json.loads(line))
    print(f"      共 {len(chunks)} 条")

    texts = [c["text"] for c in chunks]
    # 文档侧不加指令前缀
    print("[3/4] 编码向量（normalize）...")
    emb = model.encode(
        texts, normalize_embeddings=True, show_progress_bar=True
    ).tolist()

    meta_keys = ["编", "章", "节", "条号", "变体", "层级路径"]
    metadatas = [{k: c.get(k, "") for k in meta_keys} for c in chunks]
    ids = [f"art_{i}" for i in range(len(chunks))]

    print(f"[4/4] 写入 Chroma 集合 {COLLECTION}（{CHROMA_DIR}）...")
    client = chromadb.PersistentClient(path=CHROMA_DIR)
    # 先清掉旧集合，保证重建一致
    try:
        client.delete_collection(COLLECTION)
    except Exception:
        pass
    col = client.create_collection(
        COLLECTION, metadata={"hnsw:space": "cosine"}
    )
    # Chroma 单次 add 有上限，分批写入（每批 200）
    B = 200
    for i in range(0, len(chunks), B):
        col.add(
            ids=ids[i:i + B],
            embeddings=emb[i:i + B],
            documents=texts[i:i + B],
            metadatas=metadatas[i:i + B],
        )
    print(f"完成：Chroma 集合 {COLLECTION} 已写入 {len(chunks)} 条向量。")

    # 新进程自检：写入过程不报错，加载失败只在下次启动暴露（见 chroma_selfcheck）
    from chroma_selfcheck import verify_collection

    check = verify_collection(CHROMA_DIR, COLLECTION, ids[0], len(chunks))
    if not check["ok"]:
        raise SystemExit(f"自检失败，集合下次启动将无法加载：{check['message']}")
    print(f"      新进程自检通过：{check['count']} 条可加载，样本 {check['sample_id']} 查回自身。")


if __name__ == "__main__":
    main()
