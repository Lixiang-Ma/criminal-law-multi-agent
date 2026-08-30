# -*- coding: utf-8 -*-
"""
L2 · StateGraph 装配

完整流转路径（对应需求 2）：

    START → intake ─┬─(空输入)────────────────────────────→ fallback → END
                    └→ router ─┬─(unknown)────────────────→ fallback
                               └→ retrieve → retrieval_gate
                                                 ├─(retry)─────→ retrieve   ⟲ 放宽重试
                                                 ├─(无结果)─────→ fallback
                                                 ├─(retrieval)─→ finalize   直出法条
                                                 └─(analysis/drafting)→ analyze
                                                                        │
                                        ┌───────────────────────────────┤
                                        │            after_analyze      │
                                    (drafting)                   (analysis)
                                        ↓                             ↓
                                      draft ──────────────────────→ validate
                                                                      ↓
                                                              validation_gate
                                                 ├─(passed)──────────→ finalize
                                                 ├─(引用类问题)───────→ analyze  ⟲
                                                 ├─(仅转写问题)───────→ draft    ⟲
                                                 └─(回环耗尽)─────────→ finalize（带警示）
                                                                      ↓
                                                                     END

两处 ⟲ 是有界回环：分别由 RETRIEVAL_MAX_RETRY 与 VALIDATION_MAX_RETRY 约束，
叠加 GRAPH_RECURSION_LIMIT 作为最后的硬保险，杜绝无限循环烧钱。
"""
from __future__ import annotations

import os
from typing import Any, Optional

import config
from app.graph import routers
from app.observability.logging import get_logger

_logger = get_logger("graph.builder")
from app.graph.agents.adversarial import adversarial_node
from app.graph.agents.analyze import analyze_node
from app.graph.agents.draft import draft_node
from app.graph.agents.fallback import fallback_node
from app.graph.agents.finalize import finalize_node
from app.graph.agents.human_review import human_review_node
from app.graph.agents.intake import intake_node
from app.graph.agents.retrieve import retrieve_node
from app.graph.agents.router import router_node
from app.graph.agents.validate import validate_node
from app.graph.state import GraphState

_compiled = None


def build_graph():
    """构建未编译的 StateGraph（供可视化、测试拓扑用）。"""
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(GraphState)

    # ---------------- 节点注册 ----------------
    g.add_node("intake", intake_node)
    g.add_node("router", router_node)
    g.add_node("retrieve", retrieve_node)
    g.add_node("retrieval_gate", routers.retrieval_gate)
    g.add_node("adversarial", adversarial_node)
    g.add_node("analyze", analyze_node)
    g.add_node("draft", draft_node)
    g.add_node("validate", validate_node)
    g.add_node("validation_gate", routers.validation_gate)
    g.add_node("human_review", human_review_node)
    g.add_node("fallback", fallback_node)
    g.add_node("finalize", finalize_node)

    # ---------------- 边 ----------------
    g.add_edge(START, "intake")

    g.add_conditional_edges("intake", routers.after_intake,
                            {"router": "router", "fallback": "fallback"})

    g.add_conditional_edges("router", routers.after_router,
                            {"retrieve": "retrieve", "fallback": "fallback"})

    g.add_edge("retrieve", "retrieval_gate")

    g.add_conditional_edges("retrieval_gate", routers.after_retrieval_gate, {
        "retrieve": "retrieve",             # ⟲ 放宽重试
        "analyze": "adversarial",           # 研判/文书意图先经控辩对抗再研判
        "finalize": "finalize",             # 检索类意图直出法条
        "fallback": "fallback",
    })
    # 控辩对抗子图：仅对研判/文书意图生效（retrieval 查条文意图在 finalize 分支已直出）。
    # 对抗失败安全降级（节点内 try/except + 幂等），绝不阻断 analyze。
    g.add_edge("adversarial", "analyze")

    g.add_conditional_edges("analyze", routers.after_analyze, {
        "draft": "draft",             # 文书类
        "validate": "validate",       # 咨询类
        "fallback": "fallback",
    })

    g.add_edge("draft", "validate")
    g.add_edge("validate", "validation_gate")

    g.add_conditional_edges("validation_gate", routers.after_validation_gate, {
        "finalize": "finalize",             # 先产出答案，再走复核闸门
        "analyze": "analyze",               # ⟲ 引用类问题回到研判
        "draft": "draft",                   # ⟲ 仅转写问题回到文书
        "fallback": "fallback",
    })

    # 【HITL】finalize 之后先按 after_finalize 路由：
    #   · 初次产出且尚未复核（action=None） → human_review（真正中断等人）
    #   · 修改回环中（revision_active）     → human_review（重生成后再中断）
    #   · 已给出 approve/reject 决议         → END（收口）
    # human_review 之后按 after_human_review 路由：
    #   · revise 且未达上限 → analyze（带 human_feedback 重生成，改完再 finalize+中断）
    #   · approve / reject / 达上限 → finalize（把复核结论渲染进最终答案）
    #   · 未触发复核（直通）    → END（避免对同一条报告重复 finalize）
    # fallback 不接复核闸门：那条路本就是"系统答不了"的降级出口。
    g.add_conditional_edges("finalize", routers.after_finalize,
                            {"human_review": "human_review", "END": END})
    g.add_conditional_edges("human_review", routers.after_human_review,
                            {"analyze": "analyze", "finalize": "finalize", "END": END})
    g.add_edge("fallback", END)

    return g


def get_graph(checkpointer: Optional[Any] = None, force_rebuild: bool = False):
    """
    返回编译后的可执行 Graph（进程内单例）。

    checkpointer 让多轮对话可以按 session_id（= LangGraph thread_id）续跑，
    也是未来接入 human_review 中断/恢复的前提。

    默认（config.CHECKPOINT_TYPE="sqlite"）使用 SqliteSaver，会话落地到
    config.CHECKPOINT_DB，进程重启、多进程/水平扩展均可续跑，企业级可用。
    集群部署可升级为 PostgresSaver；调试可设 CHECKPOINT_TYPE=memory 退回内存版。
    """
    global _compiled
    if _compiled is not None and not force_rebuild:
        return _compiled

    if config.GRAPH_WARMUP_ON_BUILD:
        warmup()

    g = build_graph()

    if checkpointer is None and config.GRAPH_ENABLE_CHECKPOINT:
        checkpointer = _default_checkpointer()

    _compiled = g.compile(checkpointer=checkpointer) if checkpointer else g.compile()
    return _compiled


def warmup(verbose: bool = False) -> dict:
    """
    预加载 RAG 重型资源，把模型加载成本挪出请求链路。

    【这是踩过坑之后加的，不是可选优化】
    不预热时的实测表现：首个请求内冷加载 bge-base(0.4GB) + bge-reranker-v2-m3(2.2GB)
    共需 14s+，而 MCP 工具层对 READ 类工具设了 10s、rerank 管线设了 25s 的超时预算。
    结果是首次调用必然 TIMEOUT，触发 3 次重试全部超时，
    单次链路耗时 260s 且召回为空 —— 系统看起来"检索能力完全失效"，
    实际只是模型没加载完。这类冷启动事故在线上极难从日志上直接看出根因。

    预热失败不阻断启动：检索仍可工作，只是首个请求会慢，
    让服务因预热失败而起不来是更糟的选择。
    """
    try:
        from app.rag.warmup import preload
        return preload(verbose=verbose)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _memory_checkpointer():
    """兼容 langgraph 不同版本的内存 checkpointer 命名（仅调试用）。"""
    try:
        from langgraph.checkpoint.memory import InMemorySaver
        return InMemorySaver()
    except ImportError:
        try:
            from langgraph.checkpoint.memory import MemorySaver
            return MemorySaver()
        except ImportError:
            return None


def _default_checkpointer():
    """
    默认 checkpointer。

      - config.CHECKPOINT_TYPE == "memory" → 内存版（调试，重启丢会话）
      - 否则（默认 "sqlite"）→ SqliteSaver，会话持久化到 config.CHECKPOINT_DB，
        进程重启 / 多进程均可续跑。

    关于并发（这里曾有一处名实不符的注释，特此说明清楚）：
    SqliteSaver 持有的是**一条**跨线程共享的连接（check_same_thread=False）。
    check_same_thread=False 只是关掉 sqlite3 的线程归属检查，它本身
    **不提供**任何并发保护 —— 早期注释写成 "ThreadSafeConnection" 属于误导。
    真正让这条共享连接可用的是：
      1) SqliteSaver 内部对读写操作加了锁，序列化了同一连接上的语句；
      2) 本函数通过 app.storage.apply_pragmas 打开 WAL + busy_timeout，
         使本进程与**其他进程/其他连接**（如运维直接 sqlite3 打开该库）
         竞争写锁时会自动等待重试，而不是立刻抛 database is locked。
    缺了第 2 点，多进程部署或并发续跑时会偶发锁异常。

    若未安装 langgraph-checkpoint-sqlite，降级为内存版并告警，保证系统仍可启动。
    """
    if getattr(config, "CHECKPOINT_TYPE", "sqlite").lower() == "memory":
        return _memory_checkpointer()

    db_path = getattr(config, "CHECKPOINT_DB", "data/runtime/checkpoints.sqlite")
    parent = os.path.dirname(db_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    try:
        import sqlite3
        from langgraph.checkpoint.sqlite import SqliteSaver
        from app import storage

        conn = sqlite3.connect(db_path, check_same_thread=False)
        # 与 auth / cases 两库同一套并发配置：WAL + busy_timeout + synchronous。
        storage.apply_pragmas(conn)
        cp = SqliteSaver(conn)
        _logger.info(
            "Checkpointer 已启用 SqliteSaver → %s（WAL, busy_timeout=%sms）",
            db_path, getattr(config, "SQLITE_BUSY_TIMEOUT_MS", 5000),
        )
        return cp
    except ImportError:
        _logger.warning(
            "未安装 langgraph-checkpoint-sqlite，回退到内存 checkpointer（重启丢全部会话）")
        return _memory_checkpointer()


def render_mermaid() -> str:
    """导出 Mermaid 流程图源码，便于把实际拓扑贴进文档核对。"""
    try:
        return get_graph().get_graph().draw_mermaid()
    except Exception as e:  # noqa: BLE001
        return f"（Mermaid 渲染失败：{e}）"
