# -*- coding: utf-8 -*-
"""
MCP 工具层冒烟测试

    python tests/smoke_mcp_tools.py          # 全量（含模型加载，较慢）
    python tests/smoke_mcp_tools.py --fast   # 跳过需要加载向量/重排模型的用例
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.mcp_server.numeral import cn_to_int, int_to_cn, parse_article_ref  # noqa: E402
from app.mcp_server.registry import call_tool, list_tools                    # noqa: E402
from app.rag import store                                                    # noqa: E402

import config  # noqa: E402  —— 测试作用域内放开匿名读：产品默认拒绝匿名（见 rbac.py），本测试直接 call_tool 不传角色，需允许匿名 READ

config.RBAC_ALLOW_ANONYMOUS_READ = True

FAST = "--fast" in sys.argv
PASS, FAIL = 0, 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}  {detail}")


def brief(env, n=2):
    if not env["ok"]:
        return f"ERROR {env['error']['code']}: {env['error']['message']}"
    d = env["data"]
    if "items" in d:
        return " | ".join(
            f"{i['article_ref']} {i['text'][:22]}…" for i in d["items"][:n]
        )
    return json.dumps(d, ensure_ascii=False)[:160]


print("=" * 78)
print("0. 基础资产核对")
print("=" * 78)
chunks = store.get_chunks()
check("分片语料 507 条", len(chunks) == 507, f"实际 {len(chunks)}")
check("Chroma 集合 507 条", store.collection_count() == 507, f"实际 {store.collection_count()}")
check("工具注册数 = 4", len(list_tools()) == 4)
print(f"  已注册: {[t['name'] for t in list_tools()]}")

print()
print("=" * 78)
print("1. 中文数字归一化")
print("=" * 78)
for cn, num in [("一", 1), ("十七", 17), ("二十", 20), ("九十九", 99),
                ("一百二十", 120), ("二百三十四", 234), ("四百五十二", 452),
                ("一百零一", 101)]:
    check(f"cn_to_int('{cn}') = {num}", cn_to_int(cn) == num, f"得到 {cn_to_int(cn)}")

for ref, exp in [("第234条", (234, "")), ("234", (234, "")),
                 ("刑法第234条之一", (234, "之一")),
                 ("第二百三十四条", (234, "")),
                 ("《中华人民共和国刑法》第一百二十条之一", (120, "之一")),
                 ("第十七条之一", (17, "之一"))]:
    got = parse_article_ref(ref)
    check(f"parse('{ref}') = {exp}", got == exp, f"得到 {got}")

# 反向覆盖率：规则生成的中文数字能否覆盖真实语料
mismatch = [c["条号"] for c in chunks
            if int_to_cn(cn_to_int(c["条号"]) or 0) != c["条号"]]
print(f"  规则反向生成与语料不一致的条号: {len(mismatch)} 条 "
      f"{mismatch[:5] if mismatch else ''}")
print("  （不影响功能：精确定位走的是语料反推索引，不依赖规则生成）")

print()
print("=" * 78)
print("2. law.get_article_by_number —— 法条精准定位")
print("=" * 78)
t = time.perf_counter()
r = call_tool("law.get_article_by_number", {"article_ref": "第234条"})
check("阿拉伯数字命中", r["ok"] and r["data"]["article_no"] == 234, brief(r))
if r["ok"]:
    print(f"    → {r['data']['normalized_ref']}: {r['data']['article']['text'][:50]}…")
    print(f"    → 层级: {r['data']['article']['hierarchy_path']}")
print(f"    → 耗时 {r['meta']['latency_ms']}ms（无需向量检索）")

r = call_tool("law.get_article_by_number", {"article_ref": "第二百三十四条"})
check("中文数字命中同一条", r["ok"] and r["data"]["article_no"] == 234, brief(r))

r = call_tool("law.get_article_by_number", {"article_ref": "第120条之一", "with_context": True})
check("变体条文 + 上下文", r["ok"] and r["data"]["variant"] == "之一", brief(r))
if r["ok"] and r["data"]["context"]:
    ctx = r["data"]["context"]
    print(f"    → 前文 {len(ctx['prev'])} 条 / 后文 {len(ctx['next'])} 条")

r = call_tool("law.get_article_by_number", {"article_no": 999})
check("不存在条号 → NOT_FOUND", (not r["ok"]) and r["error"]["code"] == "NOT_FOUND", brief(r))
check("NOT_FOUND 标记为不可重试", (not r["ok"]) and r["error"]["retryable"] is False)

r = call_tool("law.get_article_by_number", {"article_ref": "abc"})
check("无法解析 → INVALID_PARAM", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

r = call_tool("law.get_article_by_number", {})
check("缺少必填参数 → INVALID_PARAM", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

r = call_tool("law.get_article_by_number", {"article_no": 234, "bad_field": 1})
check("未知参数被拦截", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

print()
print("=" * 78)
print("3. law.filter_search —— 条件过滤检索（浏览模式，不需模型）")
print("=" * 78)
r = call_tool("law.filter_search", {"book": "总则", "top_k": 3})
check("按编浏览", r["ok"] and r["data"]["mode"] == "browse", brief(r))
if r["ok"]:
    print(f"    → 总则共 {r['data']['total']} 条，返回 {r['data']['returned']} 条，"
          f"has_more={r['data']['has_more']}")
    print(f"    → {brief(r, 3)}")

r = call_tool("law.filter_search", {"chapter": "侵犯财产", "top_k": 3})
check("章名模糊匹配", r["ok"], brief(r))
if r["ok"]:
    print(f"    → resolved: {r['data']['resolved_filters']}  共 {r['data']['total']} 条")

r = call_tool("law.filter_search", {"book": "分则", "keyword": "数额较大", "top_k": 5})
check("keyword 字面过滤", r["ok"] and r["data"]["total"] > 0, brief(r))
if r["ok"]:
    print(f"    → 含'数额较大'的法条 {r['data']['total']} 条")

r = call_tool("law.filter_search", {"book": "总则", "top_k": 3, "offset": 3})
check("分页 offset 生效", r["ok"] and r["data"]["offset"] == 3, brief(r))

r = call_tool("law.filter_search", {"book": "不存在的编"})
check("非法枚举 → INVALID_PARAM", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

r = call_tool("law.filter_search", {})
check("anyOf 未满足 → INVALID_PARAM", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

print()
print("=" * 78)
print("4. 未注册工具 & 参数边界")
print("=" * 78)
r = call_tool("law.not_exist", {})
check("未知工具名返回标准信封", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

r = call_tool("law.search_articles", {"query": "盗窃", "top_k": 999})
check("top_k 越界被拦截", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

r = call_tool("law.search_articles", {"query": ""})
check("空 query 被拦截", (not r["ok"]) and r["error"]["code"] == "INVALID_PARAM", brief(r))

if FAST:
    print("\n[--fast] 跳过混合检索用例")
else:
    print()
    print("=" * 78)
    print("5. 服务预热（模型加载不得发生在请求链路内）")
    print("=" * 78)
    from app.rag.warmup import preload  # noqa: E402

    rep = preload(verbose=True)
    check("预热全部成功", all(v["ok"] for v in rep.values() if isinstance(v, dict)),
          str(rep))
    print(f"    → 预热总耗时 {rep['total_ms']}ms")

    print()
    print("=" * 78)
    print("6. law.search_articles —— 混合检索（已预热）")
    print("=" * 78)
    t = time.perf_counter()
    r = call_tool("law.search_articles",
                  {"query": "故意伤害他人身体致人死亡如何量刑", "top_k": 3,
                   "include_scores": True})
    check("混合检索返回结果", r["ok"], brief(r))
    if r["ok"]:
        d = r["data"]
        print(f"    → 策略: hybrid={d['strategy']['use_hybrid']} "
              f"rerank={d['strategy']['use_rerank']} top_k={d['strategy']['top_k']}")
        print(f"    → 降级: {d['degraded'] or '无'}")
        print(f"    → 耗时: {d['timings_ms']}")
        for it in d["items"]:
            print(f"      #{it['rank']} {it['article_ref']} "
                  f"[{it['match_source']}] score={it['score']}")
            print(f"          {it['text'][:56]}…")
        check("Top1 即为故意伤害罪(第234条)",
              d["items"][0]["article_no"] == 234,
              f"实际命中 {[i['article_no'] for i in d['items']]}")
        check("article_no 契约统一为整数",
              all(isinstance(i["article_no"], int) for i in d["items"]))

    r2 = call_tool("law.search_articles",
                   {"query": "盗窃数额巨大", "top_k": 3, "filters": {"编": "分则"}})
    check("带 filters 的检索", r2["ok"], brief(r2))
    if r2["ok"]:
        print(f"    → {brief(r2, 3)}")

    r3 = call_tool("law.filter_search",
                   {"chapter": "侵犯财产", "query": "抢劫", "top_k": 2})
    check("过滤+语义模式", r3["ok"] and r3["data"]["mode"] == "semantic", brief(r3))
    if r3["ok"]:
        print(f"    → {brief(r3, 2)}")

    r4 = call_tool("law.search_articles", {"query": "量子计算机的专利保护期限"})
    print(f"    → 无关问题的返回: {'NOT_FOUND' if not r4['ok'] else '仍有结果(语义检索特性)'}")

print()
print("=" * 78)
print(f"结果: {PASS} 通过 / {FAIL} 失败")
print("=" * 78)
sys.exit(1 if FAIL else 0)
