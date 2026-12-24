# -*- coding: utf-8 -*-
"""
刑事法律多 Agent 平台 · 命令行调试入口（L2 编排链路直接驱动）

无需启动 FastAPI，即可在终端跑通整套 LangGraph 多 Agent 工作流，
用于本地联调、链路走查、MOCK 离线验证、导出 Graph 拓扑。

示例：
  python main.py "故意伤害致人死亡应当如何量刑"
  python main.py --stream "帮我写一份关于合同诈骗合规风险的法律意见书"
  python main.py --mock "刑法第234条的内容是什么"
  python main.py --history "什么是正当防卫" "那防卫过当怎么处理"   # 多轮指代消解
  python main.py --scenario risk_assessment "我们业务员私刻公章签合同会有什么刑事风险"
  python main.py --doc-type compliance_plan "针对合同诈骗风险出一份整改方案"
  python main.py --chat                                                  # 交互式多轮
  python main.py --render-mermaid                                        # 打印 Mermaid 拓扑
  python main.py --serve --mock                                           # 启动 REST API（MOCK 模式，免密钥）
  python main.py --serve --env prod --port 9000                          # 生产环境启动 API
  python main.py --app                                                    # 启动桌面客户端（原生窗口，无需浏览器）
  python main.py --app --mock                                             # 桌面客户端 + MOCK 模式
"""
from __future__ import annotations

import argparse
import os
import sys


def _peek_mock(argv: list) -> bool:
    """LLM_MOCK 在 config 导入时即被读取，必须在 import 业务模块前确定。"""
    return "--mock" in argv


def _peek_env(argv: list) -> str:
    """APP_ENV 在 config 导入时即被读取，必须在 import 业务模块前确定。"""
    if "--env" in argv:
        i = argv.index("--env")
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


if _peek_mock(sys.argv):
    os.environ["LLM_MOCK"] = "1"

_env_arg = _peek_env(sys.argv)
if _env_arg:
    os.environ["APP_ENV"] = _env_arg


# ---------- 业务模块（延迟导入：保证 --mock 在 config 读取前生效） ----------
def _load():
    import config  # noqa: E402  (LLM_MOCK / APP_ENV 已在上方设置)
    from app.graph.runner import run, stream as stream_graph, summarize
    from app.graph.builder import render_mermaid
    from app.api import server
    return config, run, stream_graph, summarize, render_mermaid, server


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="main.py",
        description="刑事法律多 Agent 平台 · 命令行调试入口",
    )
    p.add_argument("query", nargs="*", help="用户问题（多轮可用多次，末位为当前问题）")
    p.add_argument("--stream", action="store_true", help="流式输出（进度事件 + 答案分块）")
    p.add_argument("--mock", action="store_true", help="使用本地假 LLM，无需 API Key / 网络")
    p.add_argument("--session", default="", help="会话 ID，多轮续聊用同一 ID")
    p.add_argument("--doc-type", default=None,
                   help="文书类型（起草意图时生效）：defense_points / legal_opinion / compliance_plan")
    p.add_argument("--scenario", default=None,
                   choices=["consultation", "risk_assessment", "document"],
                   help="强制指定业务场景；不填则由意图/关键词自动推断")
    p.add_argument("--case-facts", default=None, help="案情描述（研判/文书场景补充）")
    p.add_argument("--role", default="legal_staff",
                   help="RBAC 角色：lawyer / legal_staff / auditor")
    p.add_argument("--history", action="append", default=None,
                   help="对话历史（可重复：先前的轮次），与 query 共同构成多轮")
    p.add_argument("--render-mermaid", action="store_true", help="打印 Graph 的 Mermaid 拓扑后退出")
    p.add_argument("--chat", action="store_true", help="进入交互式多轮对话循环")
    p.add_argument("--serve", action="store_true",
                   help="启动统一 RESTful API 服务（默认 0.0.0.0:8000，可用 --host/--port 覆盖）")
    p.add_argument("--host", default=None, help="API 监听地址（--serve 时生效）")
    p.add_argument("--port", type=int, default=None, help="API 监听端口（--serve / --app 时生效）")
    p.add_argument("--app", action="store_true",
                   help="启动桌面客户端：原生窗口 + 本机 API（127.0.0.1），窗口关闭即退出")
    p.add_argument("--save-dir", default=None,
                   help="（--app）导出文件直接写入该目录，不弹保存对话框（自动化验收用）")
    p.add_argument("--automation", default=None,
                   help="（--app）自动化驱动目录（含 driver.js），用于端到端验收（仅调试）")
    p.add_argument("--devtools", action="store_true", help="（--app）打开 WebView2 开发者工具（F12）")
    p.add_argument("--env", default=None,
                   choices=["dev", "test", "prod"],
                   help="运行环境：dev / test / prod（覆盖 APP_ENV 环境变量）")
    return p


def _safe_utf8():
    """Windows 终端默认编码可能是 gbk，强制 utf-8 避免中文乱码。"""
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _print_summary(s: dict) -> None:
    """把执行摘要打印成易读的表格。"""
    line = "-" * 60
    print(f"\n{line}\n执行摘要")
    print(f"  链路路径   : {s.get('path', '-')}")
    print(f"  意图       : {s.get('intent', '-')}")
    print(f"  业务场景   : {s.get('scenario') or '-'}（文书类型：{s.get('doc_type') or '-'}）")
    print(f"  召回法条   : {s.get('articles', 0)} 条  (置信 {s.get('retrieval_confidence', '-')})")
    print(f"  风险等级   : {s.get('risk_level', '-')}")
    v = s.get("validation") or {}
    if v.get("score") is None:
        vtxt = "未执行（检索类意图直出，不经研判/校验）"
    else:
        vtxt = f"{'通过' if v.get('passed') else '未通过'} " \
               f"(得分 {v.get('score')}/100，问题 {v.get('issues', 0)} 处)"
    print(f"  合规校验   : {vtxt}")
    print(f"  是否降级   : {'是 ▶ ' + str(s.get('degrade_reason', '')) if s.get('degraded') else '否'}")
    print(f"  需人工复核 : {'是' if s.get('need_human_review') else '否'}")
    r = s.get("retries") or {}
    print(f"  重试次数   : 检索 {r.get('retrieval', 0)} / 校验 {r.get('validation', 0)}")
    c = s.get("cost") or {}
    print(f"  成本       : LLM 调用 {c.get('llm_calls', 0)} 次，"
          f"工具调用 {c.get('tool_calls', 0)} 次，tokens {c.get('total_tokens', 0)}")
    print(f"  全链路耗时 : {s.get('latency_ms', 0)} ms")
    print(f"  trace_id   : {s.get('trace_id', '-')}")
    print(line)


def _render_event(ev: dict, config) -> None:
    """渲染一条流式事件。stream() 的 'done' 事件携带 state 供多轮续聊。"""
    t = ev.get("type")
    if t == "progress":
        label = ev.get("label", ev.get("node", ""))
        msg = ev.get("message", "")
        lat = ev.get("latency_ms", 0)
        print(f"  [{label}] {msg}  ({lat}ms)", flush=True)
    elif t == "answer":
        print(ev.get("delta", ""), end="", flush=True)
    elif t == "done":
        print()  # 答案流结束后换行
        _print_summary(ev.get("summary") or {})
    elif t == "error":
        print(f"\n[ERROR] {ev.get('message', '')}")


def _do_query(run_fn, stream_fn, summarize, config, query, history, args, use_stream):
    """执行一次查询，返回助手回复文本（用于多轮历史续接）。"""
    kwargs = dict(
        chat_history=history,
        session_id=args.session,
        user_role=args.role,
        doc_type=args.doc_type,
        scenario=args.scenario,
        case_facts=args.case_facts,
    )
    if use_stream:
        answer = ""
        for ev in stream_fn(query, **kwargs):
            _render_event(ev, config)
            if ev.get("type") == "done":
                answer = (ev.get("state") or {}).get("final_answer") or ""
        return answer or config.FALLBACK_ANSWER
    else:
        state = run_fn(query, **kwargs)
        answer = state.get("final_answer") or config.FALLBACK_ANSWER
        print("\n" + answer)
        _print_summary(summarize(state))
        return answer


def _chat_loop(run_fn, stream_fn, summarize, config, args) -> int:
    print("进入交互模式（输入 exit / quit 退出；/stream 切换流式；/role 切换角色）")
    history: list = []
    stream_mode = args.stream
    while True:
        try:
            line = input("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            break
        if not line:
            continue
        if line.lower() in ("exit", "quit"):
            break
        if line == "/stream":
            stream_mode = not stream_mode
            print(f"[流式模式 {'开' if stream_mode else '关'}]")
            continue
        if line.startswith("/role "):
            args.role = line.split(" ", 1)[1].strip() or args.role
            print(f"[角色切换为 {args.role}]")
            continue
        if line.startswith("/"):
            continue
        reply = _do_query(run_fn, stream_fn, summarize, config, line, history, args, stream_mode)
        history.append({"role": "user", "content": line})
        history.append({"role": "assistant", "content": reply})
    return 0


def main(argv: list = None) -> int:
    _safe_utf8()
    argv = argv if argv is not None else sys.argv[1:]
    args = _build_parser().parse_args(argv)

    # 桌面客户端：--app 时不走 _load()，界面外壳必须先于服务启动（见 app/client/launcher.py）
    if args.app:
        from app.client.launcher import launch
        return launch(port=args.port, save_dir=args.save_dir,
                      automation=args.automation, debug=args.devtools)

    config, run, stream_graph, summarize, render_mermaid, server = _load()

    if args.serve:
        server.serve(host=args.host, port=args.port)
        return 0

    if args.render_mermaid:
        print(render_mermaid())
        return 0

    if args.chat:
        return _chat_loop(run, stream_graph, summarize, config, args)

    query = " ".join(args.query).strip()
    if not query:
        # 没有 query 也不在交互/render 模式 → 给用法提示
        _build_parser().print_help()
        return 2

    # 组装多轮历史：--history 在先，当前 query 在后
    history = []
    for h in (args.history or []):
        h = (h or "").strip()
        if h:
            history.append({"role": "user", "content": h})
    _do_query(run, stream_graph, summarize, config, query, history, args, args.stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
