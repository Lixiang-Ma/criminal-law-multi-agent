# -*- coding: utf-8 -*-
"""
把 JuDGE 判决书数据集建入判例检索库（知识扩面）。

产出两份资产：
  1. Chroma 集合 config.CASE_COLLECTION（criminal_cases，存于 config.CHROMA_DIR）——向量召回源；
     入库文档 = Fact（≤1000 字），判决书全文绝不进向量，从源头规避"案例文字过多"。
  2. data/processed/case_index.jsonl ——判例元数据（BM25 语料 + 展示卡片），与向量解耦。

【清洗规则（实证结论）】
  - Law Articles 中 >452 的越界码（全量集仅 0.13%、属噪声）一律丢弃，只保留 ≤452 的现行刑法条号；
    data/raw/all.json 高质量子集天然零越界，但统一过滤以保证健壮性。
  - Fact / Judgment 按 config 上限截断：Judgment 全文可达 3000 字，入库仅保留 CASE_JUDGMENT_SNIPPET 摘要。

用法：
  python scripts/build_case_index.py                 # 默认用 data/raw/all.json（2505 条，零噪声，数分钟）
  python scripts/build_case_index.py --source data/raw/filtered_ext_all.jsonl   # 扩到全量 10 万（耗时较长）
"""
import argparse
import json
import os

import chromadb

import config


def load_source(path: str) -> list:
    """支持 JSON 数组（all.json）与 JSONL（filtered_ext_all.jsonl）两种格式。"""
    with open(path, encoding="utf-8") as f:
        head = f.read(1)
    if head == "[":
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _valid_articles(raw) -> list:
    """只保留 ≤452 的现行刑法条号（整数），其余（越界噪声/他法编码）丢弃。"""
    out = []
    for a in (raw or []):
        if a is None:
            continue
        try:
            n = int(str(a).strip())
        except ValueError:
            continue
        if 1 <= n <= 452:
            out.append(n)
    return out


# 判决书尾部程序性套话（上诉权告知等），对类案比对无信息量，展示时剥离
_APPEAL_MARKERS = ("如不服本判决", "如不服本判决，", "如不服本判决:")


def _clean_judgment(text: str) -> str:
    """剥离判决书尾部程序性套话（上诉权告知等），仅保留裁判主文。"""
    for m in _APPEAL_MARKERS:
        idx = text.find(m)
        if idx != -1:
            return text[:idx].rstrip(" 。；;，")
    return text


def build(source: str):
    print(f"[1/5] 读取数据集 {source} ...")
    raw = load_source(source)
    print(f"      共 {len(raw)} 条")

    print("[2/5] 清洗 + 抽字段（过滤越界法条 / 截断 Fact·Judgment）...")
    records = []
    skipped = 0
    for idx, rec in enumerate(raw):
        fact = (rec.get("Fact") or "")[: config.CASE_FACT_MAX_CHARS]
        judgment = rec.get("Judgment") or ""
        articles = _valid_articles(rec.get("Law Articles"))
        if not fact and not judgment:
            skipped += 1
            continue
        # 数据集字段为 CaseId（首字母小写 d）；缺失时回退到 case_{idx}（与 Chroma id 对齐）
        cid = rec.get("CaseId") or rec.get("CaseID") or rec.get("case_id") or f"case_{idx}"
        records.append(
            {
                "case_id": str(cid),
                # Crime Type / Sentence / Fine 在数据集里本就是列表（多值），原样保留
                "crime_type": rec.get("Crime Type") or rec.get("crime_type") or "",
                "law_articles": articles,
                "sentence": rec.get("Sentence") or rec.get("sentence") or "",
                "fine": rec.get("Fine") or rec.get("fine") or "",
                "fact": fact,
                # 判决书仅保留摘要入库：核心防"案例文字过多"阀门；
                # 同时剥离尾部"如不服本判决…"程序性套话，只留裁判主文
                "judgment_snippet": _clean_judgment(judgment)[: config.CASE_JUDGMENT_SNIPPET],
            }
        )
    print(f"      有效 {len(records)} 条，跳过 {skipped} 条（无 Fact/ Judgment）")

    # 写元数据（BM25 语料 + 展示卡片）
    idx_path = config.resolve_path(config.CASE_INDEX_PATH)
    with open(idx_path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[3/5] 元数据已写入 {idx_path}")

    # 向量建库
    print(f"[4/5] 编码向量并写入 Chroma 集合 {config.CASE_COLLECTION} ...")
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(config.resolve_path(config.EMBED_MODEL))
    model.max_seq_length = 512  # 与 build_chroma.py / embedder.py 对齐

    texts = [r["fact"] or r["judgment_snippet"] for r in records]
    emb = model.encode(texts, normalize_embeddings=True, show_progress_bar=True).tolist()

    metadatas = []
    for r in records:
        metadatas.append(
            {
                "case_id": r["case_id"],
                "crime_type": r["crime_type"],
                # Chroma 元数据不存 list，法条号以逗号串存储（检索层只展示，不参与过滤）
                "law_articles": ",".join(str(x) for x in r["law_articles"]),
                "sentence": str(r["sentence"]),
                "fine": str(r["fine"]),
                "judgment_snippet": r["judgment_snippet"],
            }
        )
    ids = [f"case_{i}" for i in range(len(records))]

    client = chromadb.PersistentClient(path=config.resolve_path(config.CHROMA_DIR))
    try:
        client.delete_collection(config.CASE_COLLECTION)
    except Exception:
        pass
    col = client.create_collection(
        config.CASE_COLLECTION, metadata={"hnsw:space": "cosine"}
    )
    B = 200
    for i in range(0, len(records), B):
        col.add(
            ids=ids[i : i + B],
            embeddings=emb[i : i + B],
            documents=texts[i : i + B],
            metadatas=metadatas[i : i + B],
        )

    print(f"[5/5] 完成：判例集合已写入 {len(records)} 条向量。")
    print(f"      向量召回：Chroma::{config.CASE_COLLECTION}")
    print(f"      BM25/展示：{idx_path}")

    # 新进程自检：写入过程不报错，加载失败只在下次启动暴露（见 chroma_selfcheck）
    from chroma_selfcheck import verify_collection

    chroma_dir = config.resolve_path(config.CHROMA_DIR)
    check = verify_collection(chroma_dir, config.CASE_COLLECTION, ids[-1], len(records))
    if not check["ok"]:
        raise SystemExit(f"自检失败，集合下次启动将无法加载：{check['message']}")
    print(f"      新进程自检通过：{check['count']} 条可加载，末尾样本 {check['sample_id']} 查回自身。")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="构建 JuDGE 判例检索库")
    ap.add_argument(
        "--source",
        default=config.CASE_SOURCE_DEFAULT,
        help=f"数据集路径，默认 {config.CASE_SOURCE_DEFAULT}",
    )
    args = ap.parse_args()
    if not os.path.exists(args.source):
        raise SystemExit(f"数据集不存在: {args.source}")
    build(args.source)
