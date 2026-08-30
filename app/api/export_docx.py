# -*- coding: utf-8 -*-
"""
DOCX 导出（零依赖 · 纯 OOXML + zipfile）

把「最终答案（Markdown）+ 可溯源引用标注」打包成标准 .docx 文件。
不依赖 python-docx，用标准库 zipfile 直接构造 Open XML 包，
保证离线、无第三方依赖即可产出可被 Word / WPS 打开的文档。

能力：
  - Markdown 标题（#/##/###）→ Word 标题样式
  - 行内 **加粗** → <w:b>
  - Markdown 表格（| a | b | 分隔行） → Word 表格
  - 末尾强制追加「引用标注（可溯源）」章节，列出每条法条引用的条号/原文片段，
    实现"带引用标注的导出"。
"""
from __future__ import annotations

import io
import json
import time
import zipfile
from typing import Any, Dict, List
from xml.sax.saxutils import escape

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _esc(text: str) -> str:
    return escape(text or "", {'"': "&quot;"})


def _runs(text: str) -> str:
    """把一行文本中的 **加粗** 转成 Word 加粗 run，其余为普通 run。"""
    out = []
    parts = text.split("**")
    for i, seg in enumerate(parts):
        if not seg:
            continue
        bold = (i % 2 == 1)
        out.append(
            f'<w:r><w:rPr>{"<w:b/>" if bold else ""}</w:rPr>'
            f'<w:t xml:space="preserve">{_esc(seg)}</w:t></w:r>'
        )
    if not out:
        out.append('<w:r><w:t xml:space="preserve"></w:t></w:r>')
    return "".join(out)


def _para(text: str, style: str = None, spacing: bool = True) -> str:
    ppr = ""
    if style:
        ppr += f'<w:pStyle w:val="{style}"/>'
    if spacing:
        ppr += '<w:spacing w:after="120" w:line="276" w:lineRule="auto"/>'
    ppr_xml = f"<w:pPr>{ppr}</w:pPr>" if ppr else ""
    return f"<w:p>{ppr_xml}{_runs(text)}</w:p>"


def _heading(text: str, level: int) -> str:
    style = f"Heading{level}"
    return _para(text.strip(), style=style, spacing=True)


def _table(rows: List[List[str]]) -> str:
    ncols = max((len(r) for r in rows), default=1)
    cells_xml = []
    for r in rows:
        row_xml = ["<w:tr>"]
        for c in r:
            row_xml.append(
                "<w:tc><w:tcPr><w:tcW w:w=\"0\" w:type=\"auto\"/>"
                "<w:tcBorders>"
                '<w:top w:val="single" w:sz="4" w:color="auto"/>'
                '<w:left w:val="single" w:sz="4" w:color="auto"/>'
                '<w:bottom w:val="single" w:sz="4" w:color="auto"/>'
                '<w:right w:val="single" w:sz="4" w:color="auto"/>'
                "</w:tcBorders></w:tcPr>"
                f"<w:p>{_runs(c.strip())}</w:p></w:tc>"
            )
        row_xml.append("</w:tr>")
        cells_xml.append("".join(row_xml))
    return (
        '<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>'
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:color="auto"/>'
        '<w:left w:val="single" w:sz="4" w:color="auto"/>'
        '<w:bottom w:val="single" w:sz="4" w:color="auto"/>'
        '<w:right w:val="single" w:sz="4" w:color="auto"/>'
        '<w:insideH w:val="single" w:sz="4" w:color="auto"/>'
        '<w:insideV w:val="single" w:sz="4" w:color="auto"/>'
        "</w:tblBorders></w:tblPr>"
        "<w:tblGrid>" + '<w:gridCol w:w="0"/>' * ncols + "</w:tblGrid>"
        + "".join(cells_xml)
        + "</w:tbl>"
    )


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and "|" in s[1:]


def _is_separator(line: str) -> bool:
    s = line.strip().replace("|", "").replace(" ", "")
    return bool(s) and all(c in "-:" for c in s)


def _split_table(block_lines: List[str]) -> List[List[str]]:
    rows = []
    for ln in block_lines:
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        rows.append(cells)
    return rows


def _body_xml(answer: str, citations: List[Dict[str, Any]]) -> str:
    """把 Markdown 文本转成 Word body 的 XML 片段。"""
    lines = (answer or "").splitlines()
    parts: List[str] = []

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # 标题
        if stripped.startswith("#"):
            level = 0
            while level < 3 and stripped[level:level + 1] == "#":
                level += 1
            parts.append(_heading(stripped[level:].strip(), level))
            i += 1
            continue

        # 表格块（表头 + 分隔行 + 数据行）
        if _is_table_row(line) and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            header = line
            j = i + 2  # 跳过分隔行，从第一条数据行开始
            data = []
            while j < len(lines) and _is_table_row(lines[j]):
                data.append(lines[j])
                j += 1
            rows = _split_table([header]) + _split_table(data)
            parts.append(_table(rows))
            i = j
            continue

        # 空行
        if not stripped:
            i += 1
            continue

        # 普通段落（合并连续非空、非表格、非标题行）
        para_lines = [stripped]
        i += 1
        while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith("#") \
                and not _is_table_row(lines[i]):
            para_lines.append(lines[i].strip())
            i += 1
        parts.append(_para(" ".join(para_lines)))

    # ---------- 引用标注附录（可溯源） ----------
    # 若正文已自带「法律依据」且含原文片段（自我溯源），则不再重复追加，
    # 避免导出文档里出现两份引用清单、且「可溯源」字样重复。
    _ans_has_traceable = ("法律依据" in answer) and ("原文片段" in answer)
    if citations and not _ans_has_traceable:
        parts.append(_heading("引用标注（可溯源）", 2))
        parts.append(
            _para("以下为本次输出所依据的法律条文与原文片段，供核验与引用。", spacing=True)
        )
        for idx, c in enumerate(citations, 1):
            if not isinstance(c, dict):
                continue
            ref = c.get("article_ref") or c.get("article_id") or ""
            aid = c.get("article_id") or ""
            point = c.get("point") or ""
            snippet = c.get("snippet") or c.get("text") or ""
            line = f"[{idx}] 《中华人民共和国刑法》{ref}（{aid}）"
            if point:
                line += f"：{point}"
            parts.append(_para(line))
            if snippet:
                parts.append(_para("原文片段：" + snippet, spacing=True))
        parts.append(
            _para("本文件由刑法智能合规平台自动生成，仅供合规参考，不构成正式法律意见。",
                  spacing=True)
        )

    return "".join(parts)


def build_docx(answer: str, citations: List[Dict[str, Any]] = None,
               title: str = "刑法智能合规平台 · 分析报告") -> bytes:
    """生成 .docx 字节流。"""
    citations = citations or []
    body = _body_xml(answer, citations)

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W}"><w:body>{body}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'
        '</w:body></w:document>'
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{_W}">'
        '<w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:eastAsia="宋体" w:ascii="Calibri" w:hAnsi="Calibri"/>'
        '<w:sz w:val="21"/></w:rPr></w:rPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading1">'
        '<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/>'
        '<w:outlineLvl w:val="0"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2">'
        '<w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/>'
        '<w:outlineLvl w:val="1"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading3">'
        '<w:name w:val="heading 3"/><w:basedOn w:val="Normal"/>'
        '<w:pPr><w:keepNext/><w:spacing w:before="160" w:after="80"/>'
        '<w:outlineLvl w:val="2"/></w:pPr>'
        '<w:rPr><w:b/><w:sz w:val="23"/></w:rPr></w:style>'
        '</w:styles>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        '</Types>'
    )

    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '</Relationships>'
    )

    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ")
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f'<dc:title>{_esc(title)}</dc:title>'
        '<dc:creator>刑法智能合规平台</dc:creator>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
        '</cp:coreProperties>'
    )

    app = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        '<Application>刑法智能合规平台</Application></Properties>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document_xml)
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("word/styles.xml", styles_xml)
        z.writestr("docProps/core.xml", core)
        z.writestr("docProps/app.xml", app)
    return buf.getvalue()
