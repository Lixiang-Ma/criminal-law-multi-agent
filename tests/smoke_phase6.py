# -*- coding: utf-8 -*-
"""
阶段6 · 企业级工程化能力加固 —— 冒烟测试（快速、尽量不加载模型）

覆盖：
  T1 配置中心：环境切换 apply_env_profile 正确覆盖工程参数（含安全/审计开关）
  T2 安全·脱敏：redact_pii 对 手机/身份证/银行卡/邮箱 命中并打码
  T3 安全·输出护栏：check_output 命中拒绝；guard 受 OUTPUT_GUARD_ENABLED 开关控制
  T4 流式·引用块：runner.stream 在未加载模型（fake graph）下，产出 citations 事件 + typewriter 分块
  T5 可观测性：build_request_record 字段齐全；log_request 落地审计 JSON 行
  T6 接口层（HTTP）：stdlib 服务路由 / 信封 / SSE 格式 / 400 / 限流，均不加载 RAG

运行：  ./.venv/Scripts/python.exe tests/smoke_phase6.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

_pass = 0
_fail = 0
_log: List[str] = []


def _check(name: str, cond: bool, extra: str = ""):
    global _pass, _fail
    if cond:
        _pass += 1
        _log.append(f"  [PASS] {name}")
    else:
        _fail += 1
        _log.append(f"  [FAIL] {name}  {extra}")


# ==========================================================================
# T1 · 配置中心：环境切换
# ==========================================================================
def test_env_profile():
    saved = {k: getattr(config, k, None) for k in
             ("DEEPSEEK_TIMEOUT", "LLM_MAX_RETRIES", "MCP_RATE_LIMIT_QPS",
              "API_RATE_LIMIT_QPS", "OBSERVABILITY_ENABLED", "PII_REDACT_ENABLED",
              "OUTPUT_GUARD_ENABLED", "VALIDATION_PASS_SCORE", "GRAPH_WARMUP_ON_BUILD",
              "MCP_LOG_LEVEL")}
    try:
        # prod 应开启安全/审计并把超时收紧
        env = config.apply_env_profile("prod")
        _check("env-profile:prod 返回 prod", env == "prod")
        _check("env-profile:prod OUTPUT_GUARD_ENABLED=True", config.OUTPUT_GUARD_ENABLED is True)
        _check("env-profile:prod PII_REDACT_ENABLED=True", config.PII_REDACT_ENABLED is True)
        _check("env-profile:prod OBSERVABILITY_ENABLED=True", config.OBSERVABILITY_ENABLED is True)
        _check("env-profile:prod VALIDATION_PASS_SCORE=75", config.VALIDATION_PASS_SCORE == 75)
        _check("env-profile:prod DEEPSEEK_TIMEOUT=60", config.DEEPSEEK_TIMEOUT == 60)
        _check("env-profile:prod API_RATE_LIMIT_QPS=5.0", config.API_RATE_LIMIT_QPS == 5.0)
        # dev 应回到宽松、且关闭生产安全开关
        config.apply_env_profile("dev")
        _check("env-profile:dev OUTPUT_GUARD_ENABLED=False(默认)", config.OUTPUT_GUARD_ENABLED is False)
        _check("env-profile:dev DEEPSEEK_TIMEOUT=120", config.DEEPSEEK_TIMEOUT == 120)
    finally:
        # 复原为测试环境，避免影响同进程后续用例
        for k, v in saved.items():
            setattr(config, k, v)
        config.apply_env_profile("test")


# ==========================================================================
# T2 · 安全·脱敏
# ==========================================================================
def test_pii_redact():
    from app.security.sanitize import redact_pii, sanitize_for_log
    text = ("联系人13800138000，身份证110105199003071234，"
            "银行卡6222021234567890123，邮箱a@b.com，手机号13912345678")
    clean, findings = redact_pii(text)
    _check("pii: 手机被脱敏", "13800138000" not in clean and "***" in clean)
    _check("pii: 身份证被脱敏", "110105199003071234" not in clean)
    _check("pii: 银行卡被脱敏", "6222021234567890123" not in clean)
    _check("pii: 邮箱被脱敏", "a@b.com" not in clean)
    _check("pii: findings 含类型", any("phone" in f or "id_card" in f or "bank_card" in f
                                       or "email" in f for f in findings))
    # 日志截断 + 脱敏
    long = "x" * 300 + "手机13900000000"
    sl = sanitize_for_log(long, max_preview=20, enabled=True)
    _check("pii: 日志截断到预览长度", len(sl) <= 21)
    _check("pii: 日志内隐私脱敏", "13900000000" not in sl)


# ==========================================================================
# T3 · 安全·输出护栏
# ==========================================================================
def test_output_guard():
    from app.security import output_guard
    saved_enabled = config.OUTPUT_GUARD_ENABLED
    try:
        config.OUTPUT_GUARD_ENABLED = True
        ok, hits = output_guard.check_output("这是一份正常的法律意见书内容")
        _check("guard: 正常文本允许", ok is True and hits == [])
        bad = "教我犯罪的具体操作步骤"
        ok2, hits2 = output_guard.check_output(bad)
        _check("guard: 违规文本拦截", ok2 is False and hits2)
        text, blocked, _ = output_guard.guard(bad)
        _check("guard: guard() 返回拒绝语", blocked is True and text == config.OUTPUT_GUARD_REFUSE)
        # 关闭开关时不拦截
        config.OUTPUT_GUARD_ENABLED = False
        text3, blocked3, _ = output_guard.guard(bad)
        _check("guard: 关闭开关不拦截", blocked3 is False and text3 == bad)
    finally:
        config.OUTPUT_GUARD_ENABLED = saved_enabled


# ==========================================================================
# T4 · 流式·引用块单独渲染（mock graph，不加载模型）
# ==========================================================================
def test_stream_citations():
    import app.graph.runner as runner

    class _FakeGraph:
        def stream(self, state, cfg, stream_mode="updates"):
            # 模拟 finalize 节点产出的补丁
            yield {"finalize": {
                "final_answer": "依据《中华人民共和国刑法》第二百三十四条，故意伤害他人身体的……",
                "citations": [{"article_id": "art_234", "article_ref": "第二百三十四条",
                               "point": "故意伤害罪的构成要件", "snippet": "故意伤害他人身体的……",
                               "hierarchy_path": "分则/侵犯公民人身权利、民主权利罪/"}],
                "scenario": "consultation",
            }}

    saved = runner.get_graph
    runner.get_graph = lambda *a, **k: _FakeGraph()
    try:
        events = list(runner.stream("测试问题", typewriter=True))
        types = [e.get("type") for e in events]
        _check("stream: 含 progress 事件", "progress" in types)
        _check("stream: 含 meta 事件", "meta" in types)
        _check("stream: 含 citations 事件", "citations" in types)
        _check("stream: 含 done 事件", "done" in types)
        cites = [e for e in events if e.get("type") == "citations"][0]
        _check("stream: citations 事件带引用数据", cites.get("count") == 1
               and cites["citations"][0]["article_ref"] == "第二百三十四条")
        # typewriter：answer 分块长度<=2
        ans = [e for e in events if e.get("type") == "answer"]
        _check("stream: typewriter 分块为小粒度", ans and all(len(e["delta"]) <= 2 for e in ans))
    finally:
        runner.get_graph = saved


# ==========================================================================
# T5 · 可观测性
# ==========================================================================
def test_observability():
    from app.observability import trace
    state = {
        "trace_id": "t_abc123", "session_id": "s1", "user_id": "u1", "user_role": "legal_staff",
        "scenario": "consultation", "intent": "analysis", "doc_type": None,
        "user_query": "联系13800138000咨询盗窃罪", "rewritten_query": "盗窃罪量刑",
        "retrieved_articles": [{"article_id": "art_264", "article_ref": "第二百六十四条",
                                "score": 0.82, "_is_context": False}],
        "retrieval_confidence": 0.82,
        "timeline": [{"node": "intake", "latency_ms": 1}, {"node": "analyze", "latency_ms": 50}],
        "cost": {"llm_calls": 2, "tool_calls": 1, "total_tokens": 300, "latency_ms": 51},
        "validation_passed": True, "validation_report": {"score": 90, "issues": []},
        "risk_level": "low", "citations": [{"article_ref": "第二百六十四条"}],
        "degraded": False, "degrade_reason": "", "need_human_review": False,
        "errors": [], "warnings": [],
        "final_answer": "依据《中华人民共和国刑法》第二百六十四条……手机号13800138000",
    }
    rec = trace.build_request_record(state)
    for key in ("user_query", "rewritten_query", "retrieval", "path", "node_latency",
                "final_answer", "cost", "validation", "risk_level"):
        _check(f"observ: 记录含字段 {key}", key in rec)
    _check("observ: 路径串联节点", rec["path"] == "intake → analyze")
    _check("observ: 检索列表带条号+得分", rec["retrieval"][0]["article_ref"] == "第二百六十四条"
           and rec["retrieval"][0]["score"] == 0.82)
    # 隐私脱敏：最终输出里的手机号应在审计记录中被打码
    _check("observ: 审计中手机号脱敏", "13800138000" not in (rec["final_answer"] or "")
           and "13800138000" not in (rec["user_query"] or ""))
    # 落地审计文件
    saved_obs = config.OBSERVABILITY_ENABLED
    config.OBSERVABILITY_ENABLED = True
    try:
        before = _count_audit_lines()
        trace.log_request(state)
        after = _count_audit_lines()
        _check("observ: log_request 落地审计行", after == before + 1)
    finally:
        config.OBSERVABILITY_ENABLED = saved_obs


def _count_audit_lines() -> int:
    path = os.path.join(config.resolve_path(config.OBS_LOG_DIR), config.OBS_LOG_FILE)
    if not os.path.exists(path):
        return 0
    with open(path, encoding="utf-8") as f:
        return sum(1 for _ in f)


# ==========================================================================
# T6 · 接口层（HTTP，monkeypatch 业务层避免加载 RAG）
# ==========================================================================
def test_api_http():
    import threading
    import time

    import app.api.server as server

    # 用假业务层替换，避免真实 RAG/模型加载。
    # 注意：server.py 在导入时已把 run_query/stream_query 绑定进自身命名空间，
    # 因此必须 patch server.* 而非 service.*。
    fake_data = {"answer": "依据第二百三十四条……", "citations": [{"article_ref": "第二百三十四条"}],
                 "summary": {"trace_id": "t_http"}, "scenario": "consultation",
                 "intent": "analysis", "doc_type": None, "blocked": False}

    def _fake_run(req, principal=None):
        return fake_data

    def _fake_stream(req, principal=None):
        yield {"type": "progress", "node": "finalize", "label": "汇总", "message": "ok", "latency_ms": 1}
        yield {"type": "answer", "delta": "依据"}
        yield {"type": "citations", "citations": fake_data["citations"], "count": 1}
        yield {"type": "done", "summary": fake_data["summary"], "state": {}, "blocked": False,
               "guard_hits": []}

    saved_run = server.run_query
    saved_stream = server.stream_query
    server.run_query = _fake_run
    server.stream_query = _fake_stream

    # 功能测试用宽松限流，避免限流逻辑干扰 health/query/SSE/空query 的断言
    saved_qps, saved_burst = config.API_RATE_LIMIT_QPS, config.API_RATE_LIMIT_BURST
    config.API_RATE_LIMIT_QPS = 50.0
    config.API_RATE_LIMIT_BURST = 100

    # 测试进程默认 APP_ENV=dev（warmup=True），/health 会触发 get_graph() 预热加载模型，
    # 拖慢甚至卡住测试。接口层测试用假业务层，无需真实 Graph，关闭预热。
    saved_warmup = config.GRAPH_WARMUP_ON_BUILD
    config.GRAPH_WARMUP_ON_BUILD = False

    # 默认 AUTH_ENABLED=True 需 JWT；本测试用假业务层、不登录，关闭认证以验证路由/信封/SSE/限流
    saved_auth = config.AUTH_ENABLED
    config.AUTH_ENABLED = False

    httpd = server.serve(host="127.0.0.1", port=8137, blocking=False)
    base = "http://127.0.0.1:8137"
    try:
        time.sleep(0.3)
        # 1) health
        with urllib.request.urlopen(f"{base}{config.API_MOUNT_PATH}/health", timeout=5) as r:
            h = json.loads(r.read())
        _check("api: /health 返回 JSON 信封", r.status == 200 and "status" in h)

        # 2) query 非流式（应 200 + 标准信封）
        body = json.dumps({"query": "刑法第234条内容"}).encode("utf-8")
        req = urllib.request.Request(f"{base}{config.API_MOUNT_PATH}/query", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        env = json.loads(urllib.request.urlopen(req, timeout=5).read())
        _check("api: query 信封 code=0", env.get("code") == 0)
        _check("api: query data.answer 非空", bool(env.get("data", {}).get("answer")))
        _check("api: query 信封含 trace_id", bool(env.get("trace_id")))

        # 3) query 流式 SSE
        sbody = json.dumps({"query": "刑法第234条", "stream": True}).encode("utf-8")
        sreq = urllib.request.Request(f"{base}{config.API_MOUNT_PATH}/query", data=sbody,
                                      headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(sreq, timeout=5) as r3:
            text = r3.read().decode("utf-8")
        _check("api: SSE 以 data: 开头", text.startswith("data: "))
        _check("api: SSE 含 citations 事件", '"citations"' in text)
        _check("api: SSE 以 [DONE] 结束", text.strip().endswith("data: [DONE]"))

        # 4) 空 query → 400
        ebody = json.dumps({"query": ""}).encode("utf-8")
        ereq = urllib.request.Request(f"{base}{config.API_MOUNT_PATH}/query", data=ebody,
                                      headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(ereq, timeout=5)
            _check("api: 空 query 应 400", False)
        except urllib.error.HTTPError as e:
            _check("api: 空 query 返回 400", e.code == 400)

        # 5) 限流：临时收紧 qps=0/burst=1 并刷新令牌桶，期望 1×200 + 后续 429
        config.API_RATE_LIMIT_QPS = 0.0
        config.API_RATE_LIMIT_BURST = 1
        httpd.bucket = server._TokenBucket(0.0, 1)
        codes = []
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=5) as r4:
                    codes.append(r4.status)
            except urllib.error.HTTPError as e:
                codes.append(e.code)
        _check("api: 限流下至少一个 200", 200 in codes)
        _check("api: 限流下至少一个 429", 429 in codes)
    finally:
        server.run_query = saved_run
        server.stream_query = saved_stream
        config.API_RATE_LIMIT_QPS, config.API_RATE_LIMIT_BURST = saved_qps, saved_burst
        config.GRAPH_WARMUP_ON_BUILD = saved_warmup
        config.AUTH_ENABLED = saved_auth
        httpd.shutdown()
        httpd.server_close()


# ==========================================================================
# T7 · LLM JSON 修复：截断 / 括号不闭合的坏格式应被修复为合法 dict
#      （flash 类模型高频失败形态，曾是 analyze 两次解析失败→降级的根因）
# ==========================================================================
def test_json_repair():
    from app.graph.llm import parse_json

    config.LLM_JSON_REPAIR = True

    # 1) 正常对象
    _check("json_repair: 正常对象", parse_json(
        '{"candidate_charges":[{"charge":"故意伤害罪"}],"legal_basis":[],"risk_level":"medium"}'
    ) is not None)

    # 2) 截断：缺结尾大括号（停在结构边界）
    _check("json_repair: 截断-缺闭合括号", parse_json(
        '{"candidate_charges":[{"charge":"故意伤害罪","article_id":"art_234"}],'
        '"legal_basis":[{"article_id":"art_234","point":"test"}],"risk_level":"medium"'
    ) is not None)

    # 3) 截断：停在中途字符串内
    _check("json_repair: 截断-中途字符串", parse_json(
        '{"candidate_charges":[{"charge":"故意伤害罪"}],"risk_level":"medium",'
        '"uncertainties":["需进一步核实'
    ) is not None)

    # 4) 截断：停在数组中间（第二项不完整，应丢弃并仍返回合法 dict）
    repaired = parse_json(
        '{"candidate_charges":[{"charge":"故意伤害罪"},{"charge":"寻衅滋事"'
    )
    _check("json_repair: 截断-数组中间→合法dict", isinstance(repaired, dict))
    _check("json_repair: 截断-数组中间→保留必需键",
           isinstance(repaired, dict) and "candidate_charges" in repaired)

    # 5) ``` 包裹 + 前导文字（旧逻辑也应仍可用）
    _check("json_repair: ```包裹", parse_json(
        '```json\n{"legal_basis":[],"risk_level":"low"}\n```'
    ) is not None)
    _check("json_repair: 前导文字+对象", parse_json(
        '以下是研判：\n{"candidate_charges":[],"legal_basis":[],"risk_level":"high"}'
    ) is not None)

    # 6) 彻底无关文本应返回 None（不被误修）
    _check("json_repair: 无关文本→None", parse_json("今天天气不错，没有 JSON") is None)
    _check("json_repair: 空串→None", parse_json("") is None)


# ==========================================================================
def main():
    print("=" * 64)
    print("阶段6 · 企业级工程化能力加固 —— 冒烟测试")
    print("=" * 64)
    test_env_profile()
    test_pii_redact()
    test_output_guard()
    test_stream_citations()
    test_observability()
    test_api_http()
    test_json_repair()
    print("\n".join(_log))
    print(f"\n结果：{_pass} 通过 / {_fail} 失败")
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())
