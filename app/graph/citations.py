# -*- coding: utf-8 -*-
"""
L2 · 引用核验公共件 —— analyze 与 validate 共用的【唯一口径】

【为什么要有这个模块】
改造前系统里存在两套互不相干的引用判定：
  · analyze 节点只比对结构化字段 article_id（tools.verify_citations）
  · validate 的 C1 用正则扫【自然语言正文】里出现的「第X条」
两者看的根本不是同一个对象。后果是同一份研判产物会得到相反结论：
analyze 判"已剔除"，validate 判"编造"并记 fatal —— 而假条号其实从未离开 state，
回环重生成也无法自愈（模型看不到自己错在哪个字段）。

本模块把「条号识别 / 合法条号基线 / 文本级清洗」三件事收敛成一份实现，
两个节点必须共用，杜绝口径漂移。

【清洗的安全边界（宁可不删，不可误删）】
  1. 无法解析成整数的条号 → 原样保留（不做任何猜测性删除）
  2. 事实域解析不出任何条号（known_nos 为空）→ 调用方必须整体跳过清洗
  3. 占位符本身不含「第X条」结构 → 清洗是【幂等】的，重复执行不会二次破坏
  4. article_id / case_id / article_no 等主键字段永不参与文本清洗
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from app.mcp_server.numeral import cn_to_int, parse_article_ref

# 正文中出现的条号引用。
# 尾部 (?:之X)? 用于把「第二百零五条之一」整体吃掉 —— 否则替换后会留下裸的「之一」。
RE_CITE = re.compile(
    r"第\s*([0-9]{1,3}|[一二三四五六七八九十百零]{1,10})\s*条"
    r"(?:之[一二三四五六七八九十])?"
)

# 清洗占位符：不含「第X条」结构，保证幂等；方括号是法律文书里标准的编辑性删节记号
CITATION_REMOVED = "〔依据外条号已剔除〕"

# 候选罪名绑定失效时的展示占位（与 finalize 的默认值文案保持一致）
REF_MISSING = "依据缺失"

# 递归深度上限：LLM 返回的 JSON 理论上无环，加护栏避免异常输入把栈打爆
_MAX_DEPTH = 12

# 结构化主键字段：绝不做文本清洗，避免破坏 article_id 之类的主键
_SKIP_KEYS = frozenset({"article_id", "article_no", "case_id", "doc_type", "id"})


# ==========================================================================
# 一、条号解析
# ==========================================================================
def _to_int(raw: Any) -> Optional[int]:
    """把正则捕获到的条号片段转成正整数；无法解析一律返回 None（交给调用方保守处理）。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, float):
        return int(raw) if raw > 0 else None
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.isdigit():
        try:
            v = int(s)
        except ValueError:
            return None
        return v if v > 0 else None
    v = cn_to_int(s)
    return v if (v and v > 0) else None


def coerce_article_no(value: Any) -> Optional[int]:
    """把 item["article_no"]（可能是 int / "205" / "二百零五"）归一成整数。"""
    return _to_int(value)


def parse_ref(ref: Any) -> Tuple[Optional[int], str]:
    """解析引用字符串 → (条号整数, 变体)。非法输入返回 (None, "")，不抛异常。"""
    if not ref:
        return None, ""
    try:
        no, variant = parse_article_ref(str(ref))
    except Exception:
        return None, ""
    return (no if (no and no > 0) else None), (variant or "")


def extract_cited_numbers(text: Any) -> Set[int]:
    """抽出一段文本里出现过的全部条号（阿拉伯与中文写法都认）。"""
    out: Set[int] = set()
    if not isinstance(text, str) or not text:
        return out
    for m in RE_CITE.finditer(text):
        n = _to_int(m.group(1))
        if n:
            out.add(n)
    return out


# 召回语料里可能写有「第X条」的文本字段（法条正文 + 判例事实 / 裁判主文）
_CORPUS_TEXT_KEYS = (
    "text", "content", "full_text", "snippet",
    "fact", "judgment", "judgment_snippet", "reasoning",
)


def _is_precedent(item: Any) -> bool:
    """判例判定：与 tools.law_articles 完全同口径（判例是扩面，不是法条依据）。"""
    return isinstance(item, dict) and item.get("doc_type") == "判例"


def corpus_cited_numbers(articles: Iterable[Dict[str, Any]]) -> Set[int]:
    """
    召回【法条正文】内部出现的条号 —— 即条文自己的交叉引用。

    典型场景：第二百一十二条原文写着"犯本节第二百零一条至第二百零五条规定之罪"；
    第二百一十条原文写着"依照本法第二百六十四条的规定定罪处罚"。
    文书如实照录这段原文时，C1 会把"第二百零一条"当成模型编造并记 fatal。
    这类条号确实来自系统提供的语料，不是模型凭空生成，必须计入合法基线。

    【为什么只取法条、不取判例】
    判例的 fact / 裁判主文动辄涉及多个罪名条号，一旦并入会把基线撑得很大，
    C1 就形同虚设。判例在本系统里始终是"扩面"而非"法条依据"
    （与 tools.law_articles 同口径），因此不参与条号基线。
    """
    out: Set[int] = set()
    for a in articles or []:
        if not isinstance(a, dict) or _is_precedent(a):
            continue
        for k in _CORPUS_TEXT_KEYS:
            v = a.get(k)
            if isinstance(v, str) and v:
                out |= extract_cited_numbers(v)
    return out


def known_article_numbers(
    articles: Iterable[Dict[str, Any]],
    with_cross_refs: bool = True,
) -> Set[int]:
    """
    本轮事实域的【合法条号基线】——引用真伪判定的唯一标准。

    article_no 缺失时（mock / 老数据 / 手写信封）退回解析 article_ref，
    避免因为元数据缺口把合法引用判成编造。

    with_cross_refs=True（默认）时并入语料正文内部的交叉引用条号。
    这是"宁可漏检、不可误杀"的取舍：照录法条原文是合规行为，
    把它判成编造会让所有包含条文原文的文书一律 50 分不通过，
    校验器自身的误杀比漏检更糟——真实幻觉会淹没在噪声里。
    模型凭空写的、语料里根本没出现过的条号，依然会被正常拦截。
    """
    known: Set[int] = set()
    for a in articles or []:
        if not isinstance(a, dict):
            continue
        n = coerce_article_no(a.get("article_no"))
        if n is None:
            n, _variant = parse_ref(a.get("article_ref"))
        if n:
            known.add(n)
    if with_cross_refs:
        known |= corpus_cited_numbers(articles)
    return known


def format_article_nos(nos: Iterable[int]) -> str:
    """条号集合 → 人类可读文案。避免把 list 直接塞进 f-string 渲染成「第[201]条」。"""
    items = sorted({int(n) for n in nos or [] if _to_int(n)})
    if not items:
        return "（无）"
    return "、".join(f"第{n}条" for n in items)


def canonical_ref(article: Dict[str, Any]) -> str:
    """
    取条目的规范引用写法（含变体，且变体只拼一次）。

    与 prompts.format_articles 的渲染口径保持一致：多数带变体条目的 article_ref
    已含变体（"第二百零五条之一"），无条件拼接会渲染出"第二百零五条之一之一"，
    导致下游怎么引用都对不上。
    """
    if not isinstance(article, dict):
        return ""
    ref = str(article.get("article_ref") or "")
    variant = str(article.get("variant") or "")
    if variant and not ref.endswith(variant):
        ref += variant
    return ref


# ==========================================================================
# 二、召回语料与引文一致性（C2）
# ==========================================================================
def corpus_text(
    articles: Iterable[Dict[str, Any]],
    include_precedent: bool = True,
) -> str:
    """
    召回语料的纯文本，供引文一致性比对。

    【为什么必须拼接而不是 or 短路】
    原写法 `a.get("text") or a.get("fact") or a.get("judgment_snippet")` 只取第一个
    非空字段：判例条目既有 fact 又有 judgment_snippet，结果裁判主文永远进不了语料，
    文书如实照录判例主文会被判"与原文不一致"——这是校验器自身的误杀。

    【与 C1 的口径差异（有意而为，不是漂移）】
    C1 的条号基线只取法条（判例事实里的条号会把基线撑大）；
    C2 的引文语料则【法条 + 判例都取】，因为照录判例主文同样是合法引用。
    两者服务对象不同，各自独立成立。
    """
    parts: List[str] = []
    for a in articles or []:
        if not isinstance(a, dict):
            continue
        if not include_precedent and _is_precedent(a):
            continue
        for k in _CORPUS_TEXT_KEYS:
            v = a.get(k)
            if isinstance(v, str) and v:
                parts.append(v)
    return "\n".join(parts)


def flat_text(text: Any) -> str:
    """去掉全部空白，让"原文"与"引述"在可比形态下比对（法条正文常含排版空格）。"""
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s", "", text)


# 引号内若含这些措辞，说明这段是在复述【条文内容】而非模型自己的概括。
# 用于区分"改了字的真引述"与"加了引号的自述"——后者不应按引文标准审判。
RE_LEGAL_STYLE = re.compile(
    r"(处[^，。；]{0,12}(有期徒刑|拘役|管制|罚金|没收财产)"
    r"|并处|单处"
    r"|情节(严重|特别严重)"
    r"|数额(较大|巨大|特别巨大))"
)

# n-gram 窗口：中文 8 字足够长到排除偶然撞词，又短到能容忍局部改动
QUOTE_NGRAM = 8
# 判定阈值（实测标定：照录原文=1.0，改刑期=0.96，改罚金=0.93，删要件=0.86；
# 模型自述/术语强调=0.00~0.33，两者之间有足够间隔）
RATIO_ALTERED = 0.80      # ≥ 此值：形似原文却有改动 → fatal
RATIO_PARTIAL = 0.55      # ≥ 此值：部分形似，疑似改写 → major


def quote_overlap_ratio(
    quote: Any,
    corpus: Any,
    n: int = QUOTE_NGRAM,
) -> float:
    """
    引述片段与语料的重合度：quote 的 n-gram 有多大比例能在语料中原样找到。

    用 n-gram 而不是整串匹配，是为了容忍【局部改动】——
    整串匹配对"改了刑期""改了罚金数额"这种最危险的失真完全无区分度
    （改一字与全文编造同样判"不一致"），无法支撑分级。
    """
    q, c = flat_text(quote), flat_text(corpus)
    if not q or not c:
        return 0.0
    if len(q) < n:
        return 1.0 if q in c else 0.0
    grams = [q[i:i + n] for i in range(len(q) - n + 1)]
    return sum(1 for g in grams if g in c) / len(grams)


# classify_quote 的返回值语义
#   exact      逐字照录，通过
#   altered    形似原文但有改动（最危险：改刑期/改数额）→ fatal
#   partial    部分形似，疑似改写               → major
#   fabricated 自称条文（含法定刑措辞）却与语料无实质重合 → major
#   free       模型自述 / 术语强调，不是引述     → 不报
_QUOTE_FREE = "free"


RE_ELLIPSIS = re.compile(r"…|\.{3,}")


def has_legal_style(text: Any) -> bool:
    """引号内容是否含条文专属措辞（法定刑 / 数额档 / 并处）。"""
    return bool(RE_LEGAL_STYLE.search(flat_text(text)))


def classify_quote(
    quote: Any,
    corpus: Any,
    n: int = QUOTE_NGRAM,
) -> Tuple[str, float]:
    """
    判定一段引号内容的性质 → (类别, 重合度)。

    返回值（调用方必须显式处理 exact，否则会掉进"疑似改写"分支）：
      exact      逐字照录                    → 通过
      altered    形似原文但有改动（改刑期/数额）→ fatal
      ellipsis   省略式引用（"……"）           → major，省略是合法文书做法
      partial    部分形似，疑似改写            → 含法定刑措辞时 fatal，否则 major
      fabricated 自称条文却与语料无实质重合    → major
      free       模型自述 / 术语强调，非引述   → 不报

    【核心取舍：宁可漏检，不可误杀】
    引号在中文法律文书里大量用于【强调术语、标注分歧点、括注行为描述】，
    并不都是引述条文原文。把自述当引文审判，会让几乎所有正常文书被判 50 分不通过，
    真实幻觉反而淹没在噪声里——这与 C1 误杀是同一类错误。

    反向保护：若引号内含"处…有期徒刑""数额巨大"这类条文专属措辞，
    即便与语料重合度低也要报——那是"自称在写条文内容"，正是 C2 该抓的对象。
    """
    q, c = flat_text(quote), flat_text(corpus)
    if not q:
        return _QUOTE_FREE, 0.0
    if c and q in c:
        return "exact", 1.0
    ratio = quote_overlap_ratio(q, c, n)
    if ratio >= RATIO_ALTERED:
        return "altered", ratio
    if RE_ELLIPSIS.search(q):
        return "ellipsis", ratio          # 省略式引用：合法做法，不按改动原文论处
    if ratio >= RATIO_PARTIAL:
        return "partial", ratio
    if c and RE_LEGAL_STYLE.search(q):
        return "fabricated", ratio
    return _QUOTE_FREE, ratio


# ==========================================================================
# 三、文本级清洗
# ==========================================================================
def sanitize_text(
    text: Any,
    known_nos: Set[int],
    placeholder: str = CITATION_REMOVED,
) -> Tuple[Any, List[int]]:
    """
    把一段文本里【不在合法条号基线内】的条号就地替换为占位符。

    返回 (新文本, 被剔除的条号列表)。非字符串原样返回。
    无法解析的条号一律保留 —— 判不了的事不做猜测性破坏。
    """
    if not isinstance(text, str) or not text:
        return text, []
    if not known_nos:
        return text, []

    removed: List[int] = []

    def _repl(m: "re.Match[str]") -> str:
        n = _to_int(m.group(1))
        if n is None or n in known_nos:
            return m.group(0)          # 合法 / 无法判定 → 原样保留
        removed.append(n)
        return placeholder

    return RE_CITE.sub(_repl, text), removed


def sanitize_value(
    obj: Any,
    known_nos: Set[int],
    placeholder: str = CITATION_REMOVED,
    _depth: int = 0,
) -> Tuple[Any, List[int]]:
    """
    递归清洗任意 JSON 结构（dict / list / str），返回 (新对象, 被剔除条号列表)。

    设计取舍：
      · 原对象不被就地修改（返回新对象），避免调用方持有半清洗状态的引用；
      · 主键字段（article_id / article_no / case_id…）整体跳过；
      · 深度超过上限时原样返回，宁可漏清洗也不在异常输入上抛栈。
    """
    removed: List[int] = []

    if _depth > _MAX_DEPTH:
        return obj, removed

    if isinstance(obj, str):
        new, r = sanitize_text(obj, known_nos, placeholder)
        return new, r

    if isinstance(obj, list):
        out: List[Any] = []
        for item in obj:
            nv, r = sanitize_value(item, known_nos, placeholder, _depth + 1)
            removed.extend(r)
            out.append(nv)
        return out, removed

    if isinstance(obj, dict):
        out_d: Dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(k, str) and k in _SKIP_KEYS:
                out_d[k] = v
                continue
            nv, r = sanitize_value(v, known_nos, placeholder, _depth + 1)
            removed.extend(r)
            out_d[k] = nv
        return out_d, removed

    return obj, removed


def sanitize_analysis(
    analysis: Dict[str, Any],
    articles: Iterable[Dict[str, Any]],
    placeholder: str = CITATION_REMOVED,
) -> Tuple[Dict[str, Any], List[int]]:
    """
    研判结论的出口清洗：按本轮召回集把正文里越界的条号全部剔除。

    【安全护栏】事实域解析不出任何条号时【整体跳过清洗】并原样返回 ——
    此时若照常清洗，会把整份研判里所有「第X条」一律删空，属于灾难性误删。
    调用方应据此产生一条 warning，让问题可见而不是被静默吞掉。
    """
    if not isinstance(analysis, dict):
        return analysis, []
    known = known_article_numbers(articles)
    if not known:
        return analysis, []
    return sanitize_value(analysis, known, placeholder)


def sanitize_document(
    document: Dict[str, Any],
    articles: Iterable[Dict[str, Any]],
    placeholder: str = CITATION_REMOVED,
) -> Tuple[Dict[str, Any], List[int]]:
    """
    文书对象的出口清洗（draft 节点专用）。

    【为什么文书必须单独洗一遍】
    validate 的 _target_text 是"文书优先"：只要 state["document"] 存在，
    C1 扫的就是【文书正文】，研判结论根本不参与判定。
    因此 analyze 出口洗得再干净，也挡不住 draft 节点自己引入的越界条号
    （模型转写时会自行补罪名、补法条，这是最常见的二次幻觉入口）。
    文书与研判必须用同一基线、同一套清洗，才能与 C1 口径闭合。
    """
    if not isinstance(document, dict):
        return document, []
    known = known_article_numbers(articles)
    if not known:
        return document, []
    return sanitize_value(document, known, placeholder)
