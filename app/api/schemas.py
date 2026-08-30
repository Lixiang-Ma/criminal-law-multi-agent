# -*- coding: utf-8 -*-
"""
接口层 · 请求/响应标准模型（零依赖）

定义统一的请求/响应契约，供 stdlib 服务（server.py）及后续可能新增的
其他传输层复用，保证对外契约与内部实现解耦。

响应信封（所有接口统一）：
  {
    "code": 0,                 # 0=成功；非0=业务/系统错误（4xx→业务码，5xx→系统码）
    "message": "ok",            # 人类可读说明
    "data": { ... },            # 业务数据；出错时为 null
    "trace_id": "..."           # 全链路追踪 ID，排障时用于串联日志与审计
  }
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class QueryRequest:
    """/query 标准请求体。"""
    query: str
    scenario: Optional[str] = None
    doc_type: Optional[str] = None
    session_id: Optional[str] = None
    tenant_id: Optional[str] = None        # 由服务端从令牌注入（可信），客户端传值被覆盖
    user_id: str = "anonymous"             # 由服务端从令牌注入（可信），客户端传值被覆盖
    user_role: str = "legal_staff"         # 由服务端从令牌注入（可信），客户端传值被覆盖
    chat_history: List[Dict[str, str]] = field(default_factory=list)
    case_facts: Optional[str] = None
    stream: bool = False
    typewriter: Optional[bool] = None
    # 调用方是否有能力承接人工复核中断。
    # HTTP 入口默认 True（前端能弹复核卡片并回传结论）；
    # 批处理 / 评测脚本直调 runner 时为 False，链路照常跑完只留文字警示。
    hitl_allowed: bool = True

    def to_run_kwargs(self) -> Dict[str, Any]:
        """映射到 runner.run / runner.stream 的 new_state 入参。"""
        return {
            "chat_history": self.chat_history or None,
            "session_id": self.session_id or "",
            "tenant_id": self.tenant_id or "",
            "user_id": self.user_id,
            "user_role": self.user_role,
            "doc_type": self.doc_type,
            "scenario": self.scenario,
            "case_facts": self.case_facts,
            "hitl_allowed": self.hitl_allowed,
        }


@dataclass
class ResumeRequest:
    """
    /query/resume 请求体：把人工复核结论送回被 interrupt() 暂停的链路。

    session_id 必须是中断事件里回传的那个（服务端已按租户命名空间），
    它就是 LangGraph 的 thread_id —— 对不上就找不到那份 checkpoint。
    """
    session_id: str
    action: str = "approve"            # approve / revise / reject
    comment: str = ""                  # 复核意见（revise/reject 时应当填写）
    stream: bool = False
    typewriter: Optional[bool] = None

    def to_decision(self) -> Dict[str, Any]:
        """构造送进 human_review 节点 interrupt() 返回值的结构化决议。"""
        return {"action": self.action, "comment": self.comment}


_REVIEW_ACTIONS = ("approve", "revise", "reject")


def parse_resume_request(payload: Any) -> "tuple[Optional[ResumeRequest], Optional[str]]":
    """校验并构造 ResumeRequest。返回 (请求对象, 错误信息)。"""
    if not isinstance(payload, dict):
        return None, "请求体必须是 JSON 对象"
    sid = (payload.get("session_id") or "").strip()
    if not sid:
        return None, "session_id 不能为空（取自中断事件的 session_id）"
    action = str(payload.get("action") or "approve").strip().lower()
    if action not in _REVIEW_ACTIONS:
        return None, f"action 取值非法，应为 {'/'.join(_REVIEW_ACTIONS)}"
    comment = str(payload.get("comment") or "")
    if len(comment) > 2000:
        return None, "复核意见长度超过上限（2000 字符）"
    # 打回/要求修改却不说理由，等于把锅甩回给系统，必须写清楚
    if action in ("revise", "reject") and not comment.strip():
        return None, "选择「要求修改」或「退回」时必须填写复核意见"
    return ResumeRequest(
        session_id=sid, action=action, comment=comment,
        stream=bool(payload.get("stream", False)),
        typewriter=payload.get("typewriter"),
    ), None


def parse_query_request(payload: Any) -> "tuple[QueryRequest, Optional[str]]":
    """
    校验并构造 QueryRequest。
    返回 (请求对象, 错误信息)；错误信息非空表示 400。
    """
    if not isinstance(payload, dict):
        return None, "请求体必须是 JSON 对象"
    q = (payload.get("query") or "").strip()
    if not q:
        return None, "query 字段不能为空"
    if len(q) > 1000:  # 与 config.MCP_MAX_QUERY_CHARS 对齐，防止超长输入拖垮服务
        return None, "query 长度超过上限（1000 字符）"
    try:
        return QueryRequest(
            query=q,
            scenario=payload.get("scenario"),
            doc_type=payload.get("doc_type"),
            session_id=payload.get("session_id"),
            user_id=str(payload.get("user_id", "anonymous")),
            user_role=str(payload.get("user_role", "legal_staff")),
            chat_history=payload.get("chat_history") or [],
            case_facts=payload.get("case_facts"),
            stream=bool(payload.get("stream", False)),
            typewriter=payload.get("typewriter"),
            # hitl_allowed 刻意不从 payload 读取：
            # 客户端若能自行关闭人工复核，高风险结论就能一键绕过审批，
            # HITL 会退化成"自愿参加的流程"。是否中断由服务端决定。
        ), None
    except Exception as e:  # noqa: BLE001
        return None, f"请求解析失败：{e}"


def envelope(code: int, message: str, data: Any, trace_id: str = "") -> Dict[str, Any]:
    """统一响应信封。"""
    return {"code": code, "message": message, "data": data, "trace_id": trace_id}


def ok(data: Any, trace_id: str = "") -> Dict[str, Any]:
    return envelope(0, "ok", data, trace_id)


def fail(code: int, message: str, trace_id: str = "") -> Dict[str, Any]:
    return envelope(code, message, None, trace_id)
