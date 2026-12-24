# -*- coding: utf-8 -*-
"""
接口层 · 业务服务（传输无关）

把“一次咨询请求”的核心逻辑收敛到这里，传输层（server.py）只做协议转换，
不各自实现业务，保证契约与行为一致；将来换 ASGI 也只需重写传输层。

对外 API：
  run_query(req: QueryRequest) -> dict          # 同步：返回标准信封 data（含 answer/citations/summary）
  stream_query(req: QueryRequest) -> Generator[dict]  # 流式：逐条 yield runner 事件，由传输层包成 SSE
  resume_query(req: ResumeRequest) -> dict            # 同步：提交人工复核结论并跑完剩余链路
  resume_stream_query(req: ResumeRequest) -> Generator[dict]  # 流式版恢复
  pending_review(session_id) -> dict | None     # 查会话是否卡在人工复核（刷新页面用）
  health() -> dict                              # 健康检查 + 预热状态
  mermaid() -> str                              # Graph 拓扑源码
"""
from __future__ import annotations

from typing import Any, Dict, Generator, Optional

import config
from app.api import schemas
from app.graph import runner
from app.security import auth as auth_mod
from app.security import rbac


class ServiceError(Exception):
    """4xx/5xx 映射用。code 直接作为响应信封的 code。"""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _apply_principal(req: schemas.QueryRequest,
                     principal: Optional["auth_mod.Principal"]) -> None:
    """
    把可信主体注入请求：覆盖客户端传来的 user_id/user_role（不可信），
    并把 session_id 命名空间到租户（tenant_id:session_id），实现会话级租户隔离。

    principal 为 None 时说明处于 AUTH_ENABLED=False 的匿名模式。
    此时【绝不能沿用客户端自报的 user_role】——那等于让调用方自己给自己发权限。
    统一改写为配置里的 CLI 角色（默认 admin，仅本地调试场景会走到这里）。
    """
    if principal is None:
        req.user_id = "anonymous"
        req.user_role = getattr(config, "RBAC_CLI_ROLE", "admin")
        return
    req.user_id = principal.username
    req.user_role = principal.role
    req.tenant_id = principal.tenant_id
    req.session_id = auth_mod.namespace_session(principal.tenant_id, req.session_id)


def run_query(req: schemas.QueryRequest,
              principal: Optional["auth_mod.Principal"] = None) -> Dict[str, Any]:
    """
    同步执行一次咨询，返回标准信封的 data 部分。
    data 含：answer（最终文本）、citations（可溯源引用卡）、precedents（类案检索卡片）、
             summary（执行摘要）、scenario、intent、doc_type、blocked（是否被输出护栏拦截）。
    """
    _apply_principal(req, principal)
    state = runner.run(req.query, **req.to_run_kwargs())
    return _pack_result(state)


def stream_query(req: schemas.QueryRequest,
                 principal: Optional["auth_mod.Principal"] = None
                 ) -> Generator[Dict[str, Any], None, None]:
    """
    流式执行，逐条 yield runner 事件（dict）。
    传输层（server.py）负责把它包成 SSE 的 `data:` 行。
    """
    _apply_principal(req, principal)
    yield from runner.stream(req.query, typewriter=req.typewriter, **req.to_run_kwargs())


# ==========================================================================
# 人工复核（HITL）：提交复核结论 → 从中断点恢复
# ==========================================================================
def _review_session_id(req: "schemas.ResumeRequest",
                       principal: Optional["auth_mod.Principal"]) -> str:
    """
    解析并**强制归属**要恢复的会话。

    session_id 就是 LangGraph 的 thread_id，直接拿客户端传的值去 resume，
    等于允许任何登录用户恢复别人租户的会话、看到别人的案件内容。
    这里统一走 namespace_session（幂等），把租户前缀强行按令牌重写。
    """
    if principal is None:
        return req.session_id
    return auth_mod.namespace_session(principal.tenant_id, req.session_id)


def _assert_can_review(principal: Optional["auth_mod.Principal"]) -> None:
    """复核审批需要 WRITE 或 AUDIT 权限，仅 READ 的角色只能看不能批。"""
    if principal is None:
        return  # 匿名调试模式（AUTH_ENABLED=0），不在此处设卡
    if not rbac.check_any(principal.role, rbac.review_permissions()):
        raise ServiceError(
            403,
            f"角色 {principal.role}"
            f"（{rbac.ROLE_LABELS.get(principal.role, principal.role)}）无人工复核审批权限，"
            f"需 {' 或 '.join(rbac.review_permissions())} 权限",
        )


def resume_query(req: "schemas.ResumeRequest",
                 principal: Optional["auth_mod.Principal"] = None) -> Dict[str, Any]:
    """提交人工复核结论，同步跑完剩余链路并返回最终结果。"""
    _assert_can_review(principal)
    sid = _review_session_id(req, principal)
    try:
        state = runner.resume(sid, _decision_with_reviewer(req, principal))
    except Exception as e:  # noqa: BLE001
        raise ServiceError(409, f"该会话不在待复核状态或已过期：{e}") from e
    return _pack_result(state)


def resume_stream_query(req: "schemas.ResumeRequest",
                        principal: Optional["auth_mod.Principal"] = None
                        ) -> Generator[Dict[str, Any], None, None]:
    """流式版恢复：事件格式与 stream_query 完全一致，前端复用同一套渲染。"""
    _assert_can_review(principal)
    sid = _review_session_id(req, principal)
    yield from runner.resume_stream(
        sid, _decision_with_reviewer(req, principal), typewriter=req.typewriter)


def _decision_with_reviewer(req: "schemas.ResumeRequest",
                            principal: Optional["auth_mod.Principal"]) -> Dict[str, Any]:
    """把复核人身份一并写进决议——法律场景里"谁批的"和"批了什么"同等重要。"""
    decision = req.to_decision()
    decision["reviewer"] = principal.username if principal else "anonymous"
    decision["reviewer_role"] = principal.role if principal else config.RBAC_CLI_ROLE
    return decision


def pending_review(session_id: str,
                   principal: Optional["auth_mod.Principal"] = None
                   ) -> Optional[Dict[str, Any]]:
    """查询会话是否正卡在人工复核（客户端重启后恢复待办卡片）。只返回中断载荷。"""
    return pending_state(session_id, principal)["interrupt"]


def pending_state(session_id: str,
                 principal: Optional["auth_mod.Principal"] = None
                 ) -> Optional[Dict[str, Any]]:
    """
    查询会话是否正卡在人工复核，并取回完整现场：
      interrupt / answer（待复核的完整报告）/ citations / timeline / meta / summary。
    客户端据此在重启后原样还原"报告 + 复核单"，复核人无需盲批。
    """
    sid = (auth_mod.namespace_session(principal.tenant_id, session_id)
           if principal else session_id)
    return runner.pending_snapshot(sid)


def _pack_result(state: Dict[str, Any]) -> Dict[str, Any]:
    """
    把最终 State 打包成接口 data。

    中断态与完成态共用同一个结构，前端只需看 status 字段：
      status="interrupted" → 渲染复核卡片（answer 为空，interrupt 有值）
      status="completed"   → 正常渲染答案
    """
    itr = state.get("interrupt")
    return {
        "status": state.get("status") or ("interrupted" if itr else "completed"),
        "session_id": state.get("session_id") or "",
        "answer": state.get("final_answer") or "",
        "citations": state.get("citations") or [],
        "precedents": state.get("case_precedents") or [],
        "summary": runner.summarize(state),
        "scenario": state.get("scenario"),
        "intent": state.get("intent"),
        "doc_type": state.get("doc_type"),
        "interrupt": itr,
        "rbac_notice": state.get("rbac_notice") or "",
        "blocked": False,  # run() 内部已替换答案为拒绝语，这里不重复暴露
    }


def health() -> Dict[str, Any]:
    """健康检查。触发一次 Graph 构建以确认预热是否成功。"""
    import config
    try:
        g = None
        try:
            from app.graph.builder import get_graph
            g = get_graph()
        except Exception as e:  # noqa: BLE001
            return {"status": "degraded", "graph_ok": False,
                    "error": str(e)[:200], "env": config.APP_ENV,
                    "model": config.DEEPSEEK_MODEL}
        return {
            "status": "ok",
            "graph_ok": g is not None,
            "env": config.APP_ENV,
            "model": config.DEEPSEEK_MODEL,
            "warmup_on_build": config.GRAPH_WARMUP_ON_BUILD,
            "mock": config.LLM_MOCK,
            # 客户端据此决定登录页是否提供「免登录进入」（AUTH_ENABLED=0 的调试部署）
            "auth": "on" if config.AUTH_ENABLED else "off",
        }
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "error": str(e)[:200]}


def mermaid() -> str:
    """返回 Graph 的 Mermaid 拓扑源码（text/plain）。"""
    from app.graph.builder import render_mermaid
    return render_mermaid()
