# -*- coding: utf-8 -*-
"""
案情文档导入解析（零依赖）

把上传的案情文档解析为纯文本，供「案情材料」填充。
支持：
  - .txt / .md  ：直接解码（UTF-8，失败回退 GBK）
  - .docx        ：标准库 zipfile 读取 word/document.xml，抽取 <w:t> 文本（零依赖）
  - .pdf         ：若环境装了 pypdf 则解析；否则返回清晰的不支持提示
不支持的格式返回 (None, 提示)，由调用方决定降级策略。
"""
from __future__ import annotations

import base64
import io
import re
import zipfile
from typing import Optional, Tuple


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "gbk", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_docx(raw: bytes) -> str:
    """从 .docx 抽取正文文本（按段落换行，零依赖）。"""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    # 段落边界：</w:p>
    paras = re.split(r"</w:p>", xml)
    out = []
    for p in paras:
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, flags=re.S)
        line = "".join(texts)
        line = re.sub(r"<[^>]+>", "", line)  # 兜底剥离剩余标签
        out.append(line)
    return "\n".join(out).strip()


def _parse_pdf(raw: bytes) -> Optional[str]:
    try:
        import pypdf  # type: ignore
    except Exception:
        return None
    try:
        reader = pypdf.PdfReader(io.BytesIO(raw))
        return "\n".join((p.extract_text() or "") for p in reader.pages).strip()
    except Exception:
        return None


def parse_document(filename: str, data_b64: str) -> Tuple[Optional[str], str]:
    """
    返回 (text, note)。
    text 为 None 表示解析失败/不支持，note 给出原因或成功说明。
    """
    name = (filename or "").lower()
    try:
        raw = base64.b64decode(data_b64)
    except Exception:
        return None, "文件内容 base64 解码失败"

    if name.endswith((".txt", ".md", ".text")):
        return _decode_bytes(raw), "已按文本/Markdown 解析"

    if name.endswith(".docx"):
        try:
            text = _parse_docx(raw)
            return text, "已解析 Word(.docx) 文档"
        except Exception as e:  # noqa: BLE001
            return None, f"Word 文档解析失败：{e}"

    if name.endswith(".pdf"):
        text = _parse_pdf(raw)
        if text is None:
            return None, "当前环境未安装 PDF 解析库（pypdf），请上传 .txt / .md / .docx，或将文本直接粘贴"
        if not text:
            return None, "PDF 未提取到文本（可能为扫描件）"
        return text, "已解析 PDF 文档"

    # 无扩展名：当作纯文本尝试
    if "." not in name:
        return _decode_bytes(raw), "未识别扩展名，已按纯文本解析"

    return None, "不支持的文件类型，请上传 .txt / .md / .docx（PDF 需环境支持）"
