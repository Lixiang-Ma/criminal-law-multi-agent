# -*- coding: utf-8 -*-
"""
L4 · 向量编码器（单例）

【复用约定 — 必须与 build_chroma.py 完全一致，否则召回质量会显著劣化】
  1. 同一模型：config.EMBED_MODEL（models/bge-base-zh-v1.5）
  2. 同一截断：max_seq_length = 512
  3. 同一归一化：normalize_embeddings=True（Chroma 集合是 cosine 空间）
  4. 非对称检索：建库时文档侧【未加】前缀，故查询侧【必须加】config.BGE_QUERY_PREFIX

模型加载耗时约数秒，全进程只加载一次（懒加载 + 双检锁）。
"""
from __future__ import annotations

import threading
from typing import List

import config

_model = None
_lock = threading.Lock()


def get_model():
    """懒加载 SentenceTransformer 单例。"""
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from sentence_transformers import SentenceTransformer

                m = SentenceTransformer(config.resolve_path(config.EMBED_MODEL))
                m.max_seq_length = 512          # 与 build_chroma.py 对齐
                _model = m
    return _model


def encode_query(text: str) -> List[float]:
    """编码【查询】：加 bge 指令前缀 + 归一化。"""
    model = get_model()
    vec = model.encode(
        config.BGE_QUERY_PREFIX + text,
        normalize_embeddings=True,
    )
    return vec.tolist()


def encode_documents(texts: List[str]) -> List[List[float]]:
    """编码【文档】：不加前缀（与建库侧一致）。仅在增量入库时使用。"""
    model = get_model()
    return model.encode(texts, normalize_embeddings=True).tolist()


def warmup() -> bool:
    """服务启动预热，避免首次调用超时。"""
    try:
        encode_query("预热")
        return True
    except Exception:
        return False
