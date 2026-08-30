# -*- coding: utf-8 -*-
"""
中华人民共和国刑法(2023修正) 分片脚本
=====================================
根据对文档结构的分析，本刑法文本具有极强的层级结构：
    2 编(总则/分则) -> 15 章 -> 约37 节 -> 约507 条独立法条
且每条「第X条」都独立成行、语义自包含、长度适中(中位128字)。

=> 推荐使用【按法条(第X条)分片 + 层级元数据】方案
   - 每个 chunk = 一条法条(含"第X条之一"变体)
   - 每块附加 编/章/节/条号 层级路径，便于检索召回时带上上下文
   - 绝大多数条文 < 800 字，单条即可作为独立 chunk，无需二次切分

依赖：仅 Python 标准库(re, json)。
输入：antiword 提取的纯文本(已生成于 SRC)
输出：criminal_law_chunks.jsonl  (每行一个法条 chunk)
"""

import re
import json

# 输入：刑法原文 .doc 经 antiword 提取后的纯文本（一次性产物，放 data/raw 下）
SRC = "data/raw/criminal_law_extracted.txt"
# 输出：刑法结构化切片（落 data/processed，由 build_chroma.py 建库消费）
OUT = "data/processed/criminal_law_chunks.jsonl"

# 全角空格(U+3000)在 Windows 老版 .doc 中常被用作分隔符
ZWSP = "\u3000"
WS = "[" + ZWSP + r"\s]*"

# 层级标题正则
bian_re = re.compile("第([一二三四五六七八九十]+)编" + WS + "(.*)")
zhang_re = re.compile("第([一二三四五六七八九十]+)章" + WS + "(.*)")
jie_re = re.compile("第([一二三四五六七八九十]+)节" + WS + "(.*)")
# 法条：行首的「第X条」或「第X条之一」
arti_re = re.compile("[" + ZWSP + r"\t ]*第([零一二三四五六七八九十百0-9]+)条(之[一二三四五六七八九十])?")


def build_chunks(text: str):
    lines = text.split("\n")

    # 定位正文起点：第一个「第一条」之前最近的正文「第一编」
    first_article = next(
        (i for i, ln in enumerate(lines) if re.match(r"[" + ZWSP + r"\t ]*第一条", ln)),
        None,
    )
    if first_article is None:
        raise RuntimeError("未找到任何「第一条」，文本可能解析异常")
    body_start = first_article
    for i in range(first_article, -1, -1):
        if re.search(r"第[一二三四五六七八九十]+编", lines[i]):
            body_start = i
            break
    body = lines[body_start:]

    cur = {"编": "", "章": "", "节": ""}
    chunks = []
    buf = []
    meta = {}

    def flush():
        if buf and meta.get("条"):
            txt = "".join(buf).strip()
            if txt:
                variant = meta.get("variant", "")
                chunks.append({
                    "编": cur["编"],
                    "章": cur["章"],
                    "节": cur["节"],
                    "条号": meta["条"],
                    "变体": variant,
                    "层级路径": f'{cur["编"]} / {cur["章"]} / {cur["节"]} / 第{meta["条"]}条{variant}',
                    "text": txt,
                })

    for ln in body:
        m_b = bian_re.search(ln)
        m_z = zhang_re.search(ln)
        m_j = jie_re.search(ln)
        m_a = arti_re.match(ln)
        if m_b:
            cur["编"] = (m_b.group(2) or "").strip() or cur["编"]
            cur["章"] = ""
            cur["节"] = ""
            continue
        if m_z:
            cur["章"] = (m_z.group(2) or "").strip() or cur["章"]
            cur["节"] = ""
            continue
        if m_j:
            cur["节"] = (m_j.group(2) or "").strip() or cur["节"]
            continue
        if m_a:
            flush()
            buf = [ln]
            meta = {"条": m_a.group(1), "variant": m_a.group(2) or ""}
            continue
        buf.append(ln)
    flush()
    return chunks


def main():
    with open(SRC, encoding="utf-8", errors="ignore") as f:
        text = f.read()
    chunks = build_chunks(text)

    with open(OUT, "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    lens = [len(c["text"]) for c in chunks]
    lens.sort()
    print(f"切分法条块数 : {len(chunks)}")
    print(f"文本长度(字符) 最短/中位/最长 : {lens[0]} / {lens[len(lens)//2]} / {lens[-1]}")
    print(f"产物已写出 : {OUT}")
    print("\n示例(前3条):")
    for c in chunks[:3]:
        print(f"  [{c['层级路径']}]  {c['text'][:40]}...")


if __name__ == "__main__":
    main()
