# -*- coding: utf-8 -*-
"""
L2 · 执行入口与流式输出适配

【关于流式输出的一个诚实说明】
多 Agent 结构化链路做不了"从头到尾的 token 流"，原因很实在：
研判与文书节点输出的是 JSON，必须【完整收到才能解析】。
把 `{"fact_summary": "…` 这样的裸 JSON token 推给用户，既难看又无意义。

所以本模块提供的是【两级流式】，各司其职：

  一级 · 进度流（stream_mode="updates" + "custom"）
      每个节点完成即推送一条语义化事件："已召回 5 条法条"、"正在比对构成要件"。
      这才是多 Agent 链路真正需要的流式——链路要跑十几秒，
      用户需要知道系统在干什么，而不是盯着一个转圈。

  二级 · 答案流（answer delta）
      finalize 产出的最终答案按语义块切分后推送，
      客户端的渲染代码与真 token 流完全一致，无需区分处理。

若确实需要"纯生成式"的真 token 流（如纯咨询问答不走结构化），
可直接用 app.graph.llm.stream()，那是真流式。

【HITL：链路可能中途停下来等人】
human_review 节点会调用 interrupt() 真正暂停执行。
图的有序是 finalize → human_review，所以 finalize 一定先于中断产出 final_answer：
  · run()    返回的 State 同时带 `interrupt` 字段与 `final_answer`，调用方据此把
             完整报告与复核提示一并呈现，复核人无需先恢复链路才能看到内容；
  · stream() 先推 finalize 产出的 `answer` 事件流（完整报告），再推一条
             {"type": "interrupt", "payload": {...}} 事件并收口——报告与复核选项同屏；
  · 复核人给出意见后，调用 resume() / resume_stream()，以同一 session_id
    （= LangGraph thread_id）把 Command(resume=<意见>) 送回链路，从中断点继续跑完。
这套"暂停—恢复"完全依赖 checkpointer，因此 GRAPH_ENABLE_CHECKPOINT 必须为 True。
"""
from __future__ import annotations

import sys
import time
from typing import Any, Dict, Generator, List, Optional

import config
from app.graph.builder import get_graph
from app.graph.state import (GraphState, append_list, merge_cost, new_state,
                             total_latency_ms)
from app.observability.logging import bind_trace, get_logger
from app.observability.trace import log_request
from app.security import output_guard

_logger = get_logger("graph.runner")

# LangGraph 在 invoke 返回值 / stream 分片里用这个 key 暴露中断
_INTERRUPT_KEY = "__interrupt__"

# 这些字段在 GraphState 中带 reducer（Annotated），流式累积时必须用同样的合并语义，
# 否则后一个节点的补丁会把前面所有节点的记录覆盖掉。
_REDUCED_LIST_FIELDS = ("timeline", "errors", "warnings", "tool_calls")

# 节点 → 用户可见的进度文案
_NODE_LABEL = {
    "intake": "解析请求",
    "router": "识别意图",
    "retrieve": "检索法条",
    "retrieval_gate": "评估检索质量",
    "adversarial": "控辩对抗推演",
    "analyze": "法律研判分析",
    "draft": "起草法律文书",
    "validate": "合规校验",
    "validation_gate": "评估校验结果",
    "human_review": "人工复核闸门",
    "fallback": "生成兜底回复",
    "finalize": "汇总输出",
}

# 进度文案里的内部标识 → 用户能读懂的说法
_INTENT_LABEL = {"retrieval": "法条检索", "analysis": "法律研判", "drafting": "文书起草", "unknown": "未识别"}
_TOOL_LABEL = {"law.search_articles": "语义检索", "law.get_article_by_number": "按条号直取",
               "law.filter_search": "按条件筛选"}
_RETRIEVAL_DECISION = {"retry": "依据不足，放宽后重试", "analyze": "依据充分，进入研判",
                       "finalize": "依据充分，直接给出条文", "fallback": "无依据，转兜底说明"}
_VALIDATION_DECISION = {"finalize": "放行", "analyze": "回到研判重生成", "draft": "回到文书重写",
                        "fallback": "转兜底说明"}
_RISK_LABEL = {"high": "高", "medium": "中", "low": "低"}
_REVIEW_LABEL = {"approve": "认可出具", "revise": "要求修改", "reject": "退回"}


def _run_config(state: GraphState) -> Dict[str, Any]:
    return _thread_config(state.get("session_id", "default"))


def _thread_config(session_id: str) -> Dict[str, Any]:
    return {
        "configurable": {"thread_id": session_id or "default"},
        "recursion_limit": config.GRAPH_RECURSION_LIMIT,
    }


def extract_interrupt(obj: Any) -> Optional[Dict[str, Any]]:
    """
    从 invoke 结果 / stream 分片里取出中断载荷，统一成一个纯 dict。

    LangGraph 给的是 `{"__interrupt__": (Interrupt(value=..., id=...),)}`，
    Interrupt 是 dataclass，不能直接 json.dumps 丢给前端，这里做归一化。
    返回 None 表示没有中断。
    """
    if not isinstance(obj, dict):
        return None
    raw = obj.get(_INTERRUPT_KEY)
    if not raw:
        return None
    first = raw[0] if isinstance(raw, (list, tuple)) and raw else raw
    value = getattr(first, "value", first)
    payload: Dict[str, Any] = dict(value) if isinstance(value, dict) else {"hint": str(value)}
    payload.setdefault("kind", "human_review")
    payload["interrupt_id"] = str(getattr(first, "id", "") or "")
    return payload


def run(
    user_query: str,
    chat_history: Optional[List[Dict[str, str]]] = None,
    **kwargs,
) -> GraphState:
    """
    同步执行整条链路，返回最终 State。适合批处理、评测、单测。

    若链路在 human_review 处中断（需 hitl_allowed=True），返回的 State 里会带：
      state["interrupt"]  = {kind, reasons, preview, actions, ...}
      state["status"]     = "interrupted"
      state["session_id"] = 恢复时要回传的 thread_id
    注意：finalize 先于 human_review 执行，故 final_answer 已生成、一并随 State 返回，
    调用方（前端/同步接口）应把完整报告与复核提示同屏呈现，而非等恢复后才显示。
    """
    st = new_state(user_query, chat_history=chat_history, **kwargs)
    with bind_trace(st["trace_id"]):
        out = get_graph().invoke(st, _run_config(st))
        # invoke 返回的是 dict，补上真实总耗时（checkpointer 可能丢失 perf_counter 基准）
        out.setdefault("started_at", st["started_at"])
        out.setdefault("session_id", st["session_id"])
        out.setdefault("trace_id", st["trace_id"])
        return _post_run(out)


def resume(session_id: str,
           decision: Any,
           trace_id: str = "") -> GraphState:
    """
    从人工复核中断点恢复并跑完剩余链路（同步版）。

    decision 会被原样送进 human_review 节点里那行 `interrupt(payload)` 的返回值，
    支持三种形态（见 human_review._apply_decision）：
      "同意出具"                                  纯文本意见
      {"action": "approve"|"revise"|"reject", "comment": "..."}
      None                                        直接放行

    注意：thread_id 必须与中断时完全一致，否则读不到那份 checkpoint，
    LangGraph 会把它当成一次全新的执行（拿着 Command 却没有可恢复的中断 → 报错）。
    """
    cmd = _resume_command(decision)
    cfg = _thread_config(session_id)
    with bind_trace(trace_id or session_id):
        out = get_graph().invoke(cmd, cfg)
        # 复核可能等了几小时、甚至跨了进程：checkpoint 里的 started_at 是首跑时的起点，
        # 拿它算墙钟会把"等人复核"的时间算成链路耗时。恢复后一律按各节点耗时累计。
        out["started_at"] = None
        out.setdefault("session_id", session_id)
        return _post_run(out)


def _resume_command(decision: Any):
    from langgraph.types import Command
    return Command(resume=decision)


def _post_run(out: Dict[str, Any]) -> GraphState:
    """invoke 之后的统一收口：中断判定 → 输出护栏 → 审计日志。"""
    itr = extract_interrupt(out)
    if itr:
        # 链路暂停中：没有答案可发布，也就没有必要过输出护栏。
        # 这里仍然落一条审计日志——"某次请求被拦下等人复核"本身就是要留痕的事实。
        out["interrupt"] = itr
        out["status"] = "interrupted"
        out.pop(_INTERRUPT_KEY, None)
        _safe_log(out)
        return out  # type: ignore[return-value]

    out["status"] = "completed"
    # 阶段6·输出护栏：命中违规模式则替换为安全拒绝语（dev/test 默认关闭）
    guarded, blocked, hits = output_guard.guard(out.get("final_answer") or "")
    if blocked:
        out["final_answer"] = guarded
        out.setdefault("warnings", []).append(
            f"输出护栏已拦截（命中：{hits}），答案已替换为安全拒绝语")
    # 阶段6·可观测性：每次请求落一条结构化审计日志
    _safe_log(out)
    return out  # type: ignore[return-value]


def _safe_log(state: Dict[str, Any]) -> None:
    """审计日志失败不能反过来搞垮业务链路，但也不再静默——否则排障无据。

    双通道留痕：logger.error（结构化、带 trace_id）+ stderr 直写（logger 自身故障时兜底）。
    即便两者都失败，业务链路仍继续，绝不因审计日志搞垮主流程。
    """
    try:
        log_request(state)
    except Exception as e:  # noqa: BLE001 — 审计日志绝不能搞垮主链路
        msg = f"审计日志写入失败 trace_id={state.get('trace_id', '-')} err={e}"
        try:
            _logger.error(msg, exc_info=True)
        except Exception:  # noqa: BLE001
            pass
        print(f"[AUDIT_LOG_FAILED] {msg}", file=sys.stderr, flush=True)


def stream(
    user_query: str,
    chat_history: Optional[List[Dict[str, str]]] = None,
    answer_chunk_size: int = None,
    typewriter: bool = None,
    emit_citations: bool = None,
    **kwargs,
) -> Generator[Dict[str, Any], None, None]:
    """
    流式执行，逐事件 yield。事件类型：

      {"type": "progress",  "node", "label", "message", "latency_ms"}  # 节点进度（一级流）
      {"type": "adversarial", "prosecution", "defense", "summary"}     # 控辩对抗推演结果（创新旗舰，仅 analysis/drafting 意图产出）
      {"type": "meta",      "scenario", "doc_type", "intent"}          # 场景元信息（供前端决定渲染形态）
      {"type": "answer",    "delta"}                                    # 答案分块（打字机/按行切块）
      {"type": "citations", "citations": [...], "count"}                # 法条引用块，单独渲染引用卡
      {"type": "interrupt", "payload": {...}, "session_id"}             # 链路暂停，等人工复核
      {"type": "done",      "status", "summary": {...}, "state": {...}, "blocked", "guard_hits"}
      {"type": "error",     "message"}

    L1 接入层把它包成 SSE 即可直接对接前端；citations 事件让前端把“参考资料”单独成卡。
    命中 interrupt 时仍会先推 finalize 已产出的 `answer` 事件流（报告已生成），
    随后才推 interrupt 事件并收口——复核人看到的是完整报告而非空白。
    """
    st = new_state(user_query, chat_history=chat_history, **kwargs)
    yield from _drive_stream(
        st, _run_config(st),
        trace_id=st["trace_id"], started_at=st["started_at"],
        session_id=st["session_id"], seed=None,
        answer_chunk_size=answer_chunk_size, typewriter=typewriter,
        emit_citations=emit_citations,
    )


def resume_stream(
    session_id: str,
    decision: Any,
    trace_id: str = "",
    answer_chunk_size: int = None,
    typewriter: bool = None,
    emit_citations: bool = None,
) -> Generator[Dict[str, Any], None, None]:
    """
    从人工复核中断点恢复并流式跑完剩余链路。事件类型与 stream() 完全一致，
    前端可以复用同一套 SSE 渲染逻辑，无需为"恢复"单独写一份。

    seed 取自 checkpoint 里的历史 State——否则 stream_mode="updates" 只会给出
    恢复之后新产生的节点补丁，之前召回的法条、引用、耗时轨迹会全部凭空消失，
    最后 summary 里只剩 human_review → finalize 两步，可观测性直接失真。
    """
    cfg = _thread_config(session_id)
    yield from _drive_stream(
        _resume_command(decision), cfg,
        # 恢复后的耗时按各节点累计（见 resume() 里的说明），不再从恢复那一刻起算墙钟
        trace_id=trace_id or session_id, started_at=None,
        session_id=session_id, seed=_checkpoint_values(cfg),
        answer_chunk_size=answer_chunk_size, typewriter=typewriter,
        emit_citations=emit_citations,
    )


def _checkpoint_values(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """读取该 thread 当前 checkpoint 的 State 快照；读不到就返回空字典。

    失败不再静默：resume_stream 依赖这份 seed 还原历史 State，静默返回空会让
    恢复后的摘要只剩 human_review→finalize 两步、可观测性失真。记 warning 让排障有据。
    """
    try:
        snap = get_graph().get_state(cfg)
        return dict(snap.values or {})
    except Exception as e:  # noqa: BLE001
        _logger.warning("读取 checkpoint 快照失败，resume 时将丢失历史 State: %s", e, exc_info=True)
        return {}


def pending_interrupt(session_id: str) -> Optional[Dict[str, Any]]:
    """
    查询某会话是否正卡在人工复核上（页面刷新后要能把待办捞回来）。
    无中断返回 None。
    """
    snap = pending_snapshot(session_id)
    return snap["interrupt"] if snap else None


def pending_snapshot(session_id: str) -> Optional[Dict[str, Any]]:
    """
    取回卡在人工复核上的会话的【完整现场】，无中断返回 None。

    只捞 interrupt 载荷是不够的：客户端重启后，复核人需要看到被复核的那份完整报告
    才能签批，只给一段截断的 preview 等于让人盲批。这里把 checkpoint 里 finalize
    已产出的 final_answer / citations / timeline 一并取回。
    """
    cfg = _thread_config(session_id)
    try:
        snap = get_graph().get_state(cfg)
    except Exception as e:  # noqa: BLE001
        _logger.warning("查询 pending_interrupt 失败，无法恢复待审待办: %s", e, exc_info=True)
        return None
    payload: Optional[Dict[str, Any]] = None
    for task in (getattr(snap, "tasks", None) or ()):
        for itr in (getattr(task, "interrupts", None) or ()):
            payload = extract_interrupt({_INTERRUPT_KEY: (itr,)})
            if payload:
                break
        if payload:
            break
    if not payload:
        return None
    payload.setdefault("session_id", session_id)
    values = dict(snap.values or {})
    # checkpoint 里的 started_at 是首跑时的起点，而这份现场是事后（可能已过了几小时、
    # 跨了进程）才取回的：拿它算墙钟会把"等人复核"的时间算成链路耗时。改为按节点累计。
    values["started_at"] = None
    adv = {
        "prosecution": values.get("prosecution_view"),
        "defense": values.get("defense_view"),
        "summary": values.get("adversarial_summary"),
        "rounds": values.get("adversarial_rounds"),
        "divergence": values.get("adversarial_divergence"),
        "transcript": values.get("adversarial_transcript"),
    }
    return {
        "interrupt": payload,
        "answer": values.get("final_answer") or "",
        "citations": values.get("citations") or [],
        "timeline": [{"node": t.get("node"), "latency_ms": t.get("latency_ms", 0)}
                     for t in (values.get("timeline") or [])],
        "meta": {"scenario": values.get("scenario"), "doc_type": values.get("doc_type"),
                 "intent": values.get("intent")},
        # 控辩推演一并取回：复核人重启客户端后仍能看到控辩双方的分歧点
        "adversarial": adv if (adv["prosecution"] or adv["defense"] or adv["summary"]) else None,
        "summary": summarize(values),
    }


def _drive_stream(
    graph_input: Any,
    cfg: Dict[str, Any],
    *,
    trace_id: str,
    started_at: Optional[float],
    session_id: str,
    seed: Optional[Dict[str, Any]],
    answer_chunk_size: Optional[int],
    typewriter: Optional[bool],
    emit_citations: Optional[bool],
) -> Generator[Dict[str, Any], None, None]:
    """首跑与恢复共用的流式驱动器（两者唯一的差别只是 graph_input 与 seed）。"""
    final: Dict[str, Any] = dict(seed or {})
    answer_chunk_size = (config.STREAM_ANSWER_CHUNK_SIZE if answer_chunk_size is None
                         else answer_chunk_size)
    typewriter = config.STREAM_TYPEWRITER if typewriter is None else typewriter
    emit_citations = config.STREAM_CITATION_EVENT if emit_citations is None else emit_citations
    interrupt_payload: Optional[Dict[str, Any]] = None

    try:
        with bind_trace(trace_id):
            for chunk in get_graph().stream(graph_input, cfg, stream_mode="updates"):
                if not isinstance(chunk, dict):
                    continue
                itr = extract_interrupt(chunk)
                if itr:
                    interrupt_payload = itr
                    continue
                for node_name, patch in chunk.items():
                    if node_name == _INTERRUPT_KEY or not isinstance(patch, dict):
                        continue
                    _merge_patch(final, patch)
                    yield {
                        "type": "progress",
                        "node": node_name,
                        "label": _NODE_LABEL.get(node_name, node_name),
                        "message": _progress_message(node_name, patch),
                        "latency_ms": _last_latency(patch),
                    }
                    # 控辩对抗推演结果：结构化事件单独推送，前端可增量渲染成「对抗卡」。
                    # 仅在 adversarial 节点真正产出（开关开启 / 未幂等跳过 / 无法条）时出现；
                    # retrieval 意图或对抗被跳过时 final 不含这些字段，自然不推送。
                    if node_name == "adversarial":
                        adv_ev = {
                            "type": "adversarial",
                            "prosecution": final.get("prosecution_view"),
                            "defense": final.get("defense_view"),
                            "summary": final.get("adversarial_summary"),
                            # 功能 A：多轮辩论收敛元数据，供前端对抗卡展示回合数与分歧演化
                            "rounds": final.get("adversarial_rounds"),
                            "divergence": final.get("adversarial_divergence"),
                            "transcript": final.get("adversarial_transcript"),
                        }
                        if adv_ev["prosecution"] or adv_ev["defense"] or adv_ev["summary"]:
                            yield adv_ev

            # 恢复时 started_at 为 None：摘要里的耗时改按各节点累计。
            # 这里必须显式覆盖 —— seed 里带着首跑留下的 started_at，不覆盖就会被当成有效起点。
            final["started_at"] = started_at
            final.setdefault("session_id", session_id)
            final.setdefault("trace_id", trace_id)

            # ---------- 场景元信息（先于答案，供前端决定渲染形态） ----------
            yield {
                "type": "meta",
                "scenario": final.get("scenario"),
                "doc_type": final.get("doc_type"),
                "intent": final.get("intent"),
            }

            # ---------- 答案流（仅首跑推送） ----------
            # 首跑：先把完整答案推送给前端，再判断是否需要暂停等人工复核。
            # 恢复（resume）：答案已在首次 stream 时完整推给前端，此处 final_answer 取自
            # checkpoint 快照 seed；若再推一遍，前端会把它追加成「第二份报告」。
            # 首跑与恢复都推送答案流：
            # · 首跑（seed 为空）→ final_answer 来自本次 finalize 补丁，正常推送。
            # · 恢复（resume）→ 链路在 human_review 后会再次跑 finalize，final_answer 已是
            #   新内容（认可留痕 / 退回说明 / 修改重生成），必须重新推给前端，否则「要求修改 /
            #   退回」后报告永远停在旧内容上。前端在 resume 前会清空旧 answer，故不会拼接成两份。
            blocked = False
            hits = []
            answer = final.get("final_answer") or config.FALLBACK_ANSWER
            guarded, blocked, hits = output_guard.guard(answer)
            if blocked:
                final["final_answer"] = guarded
                final.setdefault("warnings", []).append(
                    f"输出护栏已拦截（命中：{hits}），答案已替换为安全拒绝语")
                answer = guarded

            for piece in _chunk_text(answer, answer_chunk_size, by_char=typewriter):
                yield {"type": "answer", "delta": piece}

            # ---------- 法条引用块 ----------
            if emit_citations:
                cites = final.get("citations") or []
                if cites:
                    yield {"type": "citations", "citations": cites, "count": len(cites)}

            # ---------- 人工复核中断（答案已推送，复核选项附在报告下方） ----------
            if interrupt_payload:
                interrupt_payload.setdefault("session_id", session_id)
                yield {
                    "type": "interrupt",
                    "payload": interrupt_payload,
                    "session_id": session_id,
                    "trace_id": trace_id,
                }
                yield {
                    "type": "done",
                    "status": "interrupted",
                    "summary": summarize(final),
                    "state": final,
                    "blocked": blocked,
                    "guard_hits": hits,
                }
                _safe_log(final)
                return

            # ---------- 收口 ----------
            yield {
                "type": "done",
                "status": "completed",
                "summary": summarize(final),
                "state": final,
                "blocked": blocked,
                "guard_hits": hits,
            }
            # 阶段6·可观测性：每次请求落一条结构化审计日志
            _safe_log(final)
    except Exception as e:  # noqa: BLE001 — 流式过程中的异常必须转成事件而非中断连接
        _logger.error("链路流式执行异常 trace_id=%s: %s", trace_id, e, exc_info=True)
        yield {"type": "error", "message": f"链路执行异常：{e}", "trace_id": trace_id}
        yield {"type": "answer", "delta": config.FALLBACK_ANSWER}
        yield {"type": "done", "status": "error", "summary": {"ok": False, "error": str(e)},
               "state": final, "blocked": False, "guard_hits": []}
        _safe_log(final)


def _merge_patch(acc: Dict[str, Any], patch: Dict[str, Any]) -> None:
    """
    按 State 的 reducer 语义把节点补丁并入累积快照。

    【为什么不能用 acc.update(patch)】
    stream_mode="updates" 推送的是【每个节点各自的增量补丁】，
    reducer 只在 LangGraph 内部的 State 上生效，不会作用于我们手工累积的这份快照。
    直接 update 会让后一个节点的 timeline（只含它自己那一条）
    覆盖掉前面所有节点的记录 —— 实测表现是执行摘要里的 path 只剩最后一个节点
    ("finalize")，全链路耗时与 token 成本也全部丢失，可观测性直接归零。
    """
    for k, v in patch.items():
        if v is None:
            continue
        if k in _REDUCED_LIST_FIELDS:
            acc[k] = append_list(acc.get(k), v)
        elif k == "cost":
            acc[k] = merge_cost(acc.get(k), v)
        else:
            acc[k] = v


def _progress_message(node_name: str, patch: Dict[str, Any]) -> str:
    """把节点的状态补丁翻译成一句人话，这是进度流的价值所在。

    这里只产出面向用户的措辞，节点 id / 工具名 / 路由枚举等内部标识一律换成中文说法——
    执行轨迹是给律师看的，不是给排障看的（内部值仍在 summary.path 与 State 里原样保留）。
    """
    if node_name == "router":
        return f"意图：{_INTENT_LABEL.get(patch.get('intent'), '未识别')}（{patch.get('route_reason', '')[:40]}）"
    if node_name == "retrieve":
        n = len([a for a in (patch.get("retrieved_articles") or []) if a.get("doc_type") != "判例"])
        strat = _TOOL_LABEL.get((patch.get("retrieval_strategy") or {}).get("tool"), "法条检索")
        return f"已召回 {n} 条法条（{strat}）"
    if node_name == "retrieval_gate":
        return f"检索质量判定：{_RETRIEVAL_DECISION.get(patch.get('route_decision'), '继续')}"
    if node_name == "adversarial":
        rounds = patch.get("adversarial_rounds")
        div = patch.get("adversarial_divergence")
        if rounds:
            return f"控辩推演 {rounds} 回合" + (f"，分歧度 {div:.0%}" if isinstance(div, (int, float)) else "")
        return "控辩推演未产出，已跳过"
    if node_name == "analyze":
        ana = patch.get("analysis") or {}
        n = len(ana.get("candidate_charges") or [])
        return f"研判完成：{n} 个候选罪名，风险等级 {_RISK_LABEL.get(patch.get('risk_level'), '未定')}"
    if node_name == "draft":
        doc = patch.get("document") or {}
        return f"文书已生成：{doc.get('title', '')}"
    if node_name == "validate":
        rep = patch.get("validation_report") or {}
        return (f"校验{'通过' if patch.get('validation_passed') else '未通过'}"
                f"（{rep.get('score', '?')}/100，{len(rep.get('issues') or [])} 处问题）")
    if node_name == "validation_gate":
        return f"校验后路由：{_VALIDATION_DECISION.get(patch.get('route_decision'), '放行')}"
    if node_name == "human_review":
        # 真正中断时本节点不产出进度事件（链路停住了）；走到这里只有两种情况：
        # 恢复后记录了复核结论，或压根没触发复核条件（直通）。
        act = patch.get("human_review_action")
        if not act:
            return "未触发复核条件，直接放行"
        return "复核结论已记录：" + _REVIEW_LABEL.get(act, act)
    if node_name == "fallback":
        return "已生成降级回复"
    if node_name == "finalize":
        return "结果汇总完成"
    return _NODE_LABEL.get(node_name, node_name)


def _last_latency(patch: Dict[str, Any]) -> int:
    tl = patch.get("timeline") or []
    return tl[-1].get("latency_ms", 0) if tl else 0


def _chunk_text(text: str, size: int, by_char: bool = False) -> Generator[str, None, None]:
    """把答案切成可推送的小块。"""
    if by_char:
        # 打字机效果：每次推 1~2 字，前端逐字渲染最“像”流式生成
        step = 2
        for i in range(0, len(text), step):
            yield text[i:i + step]
        return
    # 按行边界切块，避免把 Markdown 标记切断导致前端渲染错乱
    buf = ""
    for line in text.splitlines(keepends=True):
        buf += line
        if len(buf) >= size:
            yield buf
            buf = ""
    if buf:
        yield buf


def summarize(state: Dict[str, Any]) -> Dict[str, Any]:
    """执行摘要：一眼看清这次请求走了哪条路、花了多少、有没有问题。"""
    tl = state.get("timeline") or []
    cost = state.get("cost") or {}
    rep = state.get("validation_report") or {}
    return {
        "trace_id": state.get("trace_id"),
        "intent": state.get("intent"),
        "scenario": state.get("scenario"),
        "doc_type": state.get("doc_type"),
        "path": " → ".join(t.get("node", "?") for t in tl),
        "articles": len([a for a in (state.get("retrieved_articles") or []) if a.get("doc_type") != "判例"]),
        "retrieval_confidence": state.get("retrieval_confidence"),
        "risk_level": state.get("risk_level"),
        "validation": {"passed": state.get("validation_passed"), "score": rep.get("score"),
                       "issues": len(rep.get("issues") or [])},
        "degraded": state.get("degraded"),
        "need_human_review": state.get("need_human_review"),
        "human_review": {
            "action": state.get("human_review_action"),
            "done": bool(state.get("human_review_done")),
            "feedback": (state.get("human_feedback") or "")[:200],
        },
        "rbac_downgraded": bool(state.get("rbac_downgraded")),
        "retries": {"retrieval": state.get("retrieval_retry", 0),
                    "validation": state.get("validation_retry", 0)},
        "errors": len(state.get("errors") or []),
        "warnings": len(state.get("warnings") or []),
        "cost": {"llm_calls": cost.get("llm_calls", 0),
                 "tool_calls": cost.get("tool_calls", 0),
                 "total_tokens": cost.get("total_tokens", 0)},
        "latency_ms": total_latency_ms(state) if state.get("started_at") else
                      sum(t.get("latency_ms", 0) for t in tl),
        "node_latency": {t.get("node"): t.get("latency_ms") for t in tl},
    }
