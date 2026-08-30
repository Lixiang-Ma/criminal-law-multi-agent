# -*- coding: utf-8 -*-
"""
L4 · BM25 稀疏检索（零新增依赖实现）

为什么自己实现而不用 rank_bm25：
  1. 语料仅 507 条，纯 Python 实现毫秒级返回，无性能顾虑；
  2. 避免为一个 50 行的算法引入额外依赖，降低企业环境的部署与合规成本；
  3. 若环境已装 jieba 则自动启用词级分词，未装则降级为字符 n-gram —— 二者
     在中文法条短文本上的召回差异很小（bigram 能覆盖"故意伤害""数额较大"等固定搭配）。

BM25 用于补齐稠密向量的短板：**法律术语、罪名、数额等精确字面匹配**。
"""
from __future__ import annotations

import math
import re
import threading
from collections import Counter
from typing import Dict, List, Optional, Sequence, Tuple

import config
from app.rag import store

_index = None
_lock = threading.Lock()

# 中文停用词（法条高频虚词，保留会稀释区分度）
_STOP = set("的 了 和 或 与 及 其 之 在 是 对 为 以 于 者 等 有 无 不 并 从 由 上 下 中 一".split())

_jieba = None
_jieba_checked = False


def _get_jieba():
    global _jieba, _jieba_checked
    if not _jieba_checked:
        _jieba_checked = True
        if config.BM25_USE_JIEBA:
            try:
                import jieba  # type: ignore

                _jieba = jieba
            except ImportError:
                _jieba = None
    return _jieba


def tokenize(text: str) -> List[str]:
    """分词：优先 jieba，降级为 字符 unigram + bigram。"""
    text = re.sub(r"[\s，。；：、（）()《》""''【】—…·]+", "", text)
    if not text:
        return []

    jb = _get_jieba()
    if jb is not None:
        return [w for w in jb.lcut(text) if w.strip() and w not in _STOP]

    # 降级：字符级 unigram + bigram
    chars = [c for c in text if c not in _STOP]
    toks = list(chars)
    toks += [text[i:i + 2] for i in range(len(text) - 1)]
    return toks


class BM25Index:
    """标准 BM25-Okapi。"""

    def __init__(self, corpus_tokens: Sequence[List[str]], k1: float, b: float):
        self.k1 = k1
        self.b = b
        self.N = len(corpus_tokens)
        self.doc_len = [len(t) for t in corpus_tokens]
        self.avgdl = (sum(self.doc_len) / self.N) if self.N else 0.0
        self.tf: List[Counter] = [Counter(t) for t in corpus_tokens]

        df: Counter = Counter()
        for tf in self.tf:
            df.update(tf.keys())
        # 带平滑的 IDF，保证非负
        self.idf: Dict[str, float] = {
            term: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for term, n in df.items()
        }

    def search(
        self, query: str, top_n: int, allowed: Optional[set] = None
    ) -> List[Tuple[int, float]]:
        """
        返回 [(doc_index, score), ...]，按分数降序。
        allowed: 允许参与打分的文档下标集合（用于条件过滤检索），None 表示全库。
        """
        q_tokens = tokenize(query)
        if not q_tokens:
            return []

        scores: Dict[int, float] = {}
        for term in set(q_tokens):
            idf = self.idf.get(term)
            if idf is None:
                continue
            for i, tf in enumerate(self.tf):
                if allowed is not None and i not in allowed:
                    continue
                f = tf.get(term)
                if not f:
                    continue
                denom = f + self.k1 * (
                    1 - self.b + self.b * self.doc_len[i] / (self.avgdl or 1)
                )
                scores[i] = scores.get(i, 0.0) + idf * (f * (self.k1 + 1)) / denom

        return sorted(scores.items(), key=lambda x: x[1], reverse=True)[:top_n]


def get_index() -> BM25Index:
    """构建/获取全库 BM25 索引单例（507 条，构建耗时 < 1s）。"""
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                chunks = store.get_chunks()
                # 把层级路径一并纳入索引：便于"盗窃罪 第五章"这类混合查询命中
                corpus = [
                    tokenize(c.get("text", "") + " " + c.get("层级路径", ""))
                    for c in chunks
                ]
                _index = BM25Index(corpus, config.BM25_K1, config.BM25_B)
    return _index


def search(query: str, top_n: int, allowed: Optional[set] = None) -> List[Tuple[str, float]]:
    """对外接口：返回 [(article_id, score), ...]。"""
    idx = get_index()
    chunks = store.get_chunks()
    return [(chunks[i]["article_id"], s) for i, s in idx.search(query, top_n, allowed)]
