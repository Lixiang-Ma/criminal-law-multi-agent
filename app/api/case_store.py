# -*- coding: utf-8 -*-
"""
案件管理存储（零依赖 · SQLite）

面向产品化的「案件管理」能力：创建 / 列表 / 详情 / 更新 / 归档 / 保存报告。
按 tenant_id 做数据隔离，与现有认证多租户边界一致。

设计取舍：保持项目「零依赖」原则，不引入 SQLAlchemy 等 ORM，
用标准库 sqlite3 直接操作；表结构极简，便于后续演进。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional

import config
from app import storage


_DB_INIT = False


def _db_path() -> str:
    return config.resolve_path(os.getenv("CASE_DB", "data/runtime/cases.sqlite"))


def _conn() -> sqlite3.Connection:
    """统一走 app.storage.connect：WAL 之外还补齐了 busy_timeout（原先只设了 WAL）。"""
    return storage.connect(_db_path())


def init() -> None:
    """建表（幂等）。服务启动时调用一次。"""
    global _DB_INIT
    conn = _conn()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cases (
                id            TEXT PRIMARY KEY,
                tenant_id     TEXT NOT NULL,
                title         TEXT NOT NULL,
                description   TEXT,
                status        TEXT NOT NULL DEFAULT 'active',
                source_doc    TEXT,
                report_text   TEXT,
                citations_json TEXT,
                created_at    TEXT,
                updated_at    TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS case_reports (
                id            TEXT PRIMARY KEY,
                tenant_id     TEXT NOT NULL,
                case_id       TEXT NOT NULL,
                report_text   TEXT,
                citations_json TEXT,
                created_at    TEXT,
                seq           INTEGER
            )
            """
        )
        # 兼容已存在旧表（无 seq 列）：补齐列并按插入顺序回填序号
        cols = [r[1] for r in conn.execute("PRAGMA table_info(case_reports)").fetchall()]
        if "seq" not in cols:
            conn.execute("ALTER TABLE case_reports ADD COLUMN seq INTEGER")
            conn.execute(
                "UPDATE case_reports SET seq = ("
                "SELECT s.rn FROM ("
                "  SELECT id, ROW_NUMBER() OVER (PARTITION BY case_id ORDER BY rowid) AS rn "
                "  FROM case_reports) s WHERE s.id = case_reports.id)"
            )
        # 导入文书表：与 case_reports 同构，支持「多份 + 逐份删除」，不再覆盖单字段
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS case_docs (
                id          TEXT PRIMARY KEY,
                tenant_id   TEXT NOT NULL,
                case_id     TEXT NOT NULL,
                filename    TEXT,
                doc_text    TEXT,
                created_at  TEXT,
                seq         INTEGER
            )
            """
        )
        if "seq" not in [r[1] for r in conn.execute("PRAGMA table_info(case_docs)").fetchall()]:
            conn.execute("ALTER TABLE case_docs ADD COLUMN seq INTEGER")
        conn.commit()
        migrate_legacy_reports()
        migrate_legacy_docs()
    finally:
        conn.close()
    _DB_INIT = True


def migrate_legacy_reports() -> None:
    """幂等：把 cases 表里遗留的单条 report_text 迁移进 case_reports，避免旧数据丢失。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, tenant_id, report_text, citations_json, updated_at FROM cases "
            "WHERE report_text IS NOT NULL AND report_text <> ''"
        ).fetchall()
        for r in rows:
            exists = conn.execute(
                "SELECT 1 FROM case_reports WHERE tenant_id=? AND case_id=?",
                (r["tenant_id"], r["id"]),
            ).fetchone()
            if exists:
                continue
            rid = "rpt_" + uuid.uuid4().hex[:12]
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM case_reports WHERE tenant_id=? AND case_id=?",
                (r["tenant_id"], r["id"]),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO case_reports (id, tenant_id, case_id, report_text, citations_json, created_at, seq) "
                "VALUES (?,?,?,?,?,?,?)",
                (rid, r["tenant_id"], r["id"], r["report_text"],
                 r["citations_json"] or "[]", r["updated_at"] or _now(), seq),
            )
        conn.commit()
    finally:
        conn.close()


def migrate_legacy_docs() -> None:
    """幂等：把 cases 表里遗留的单条导入文书（source_doc 文件名 + description 正文）迁移进
    case_docs，避免旧数据在「追加多文书」改造后丢失。仅当 source_doc 非空且尚无 case_docs 时迁移；
    description 可能是用户手填的案件描述而非文书正文，故仅在存在导入文件名时才整体迁移。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, tenant_id, source_doc, description, updated_at FROM cases "
            "WHERE source_doc IS NOT NULL AND source_doc <> ''"
        ).fetchall()
        for r in rows:
            exists = conn.execute(
                "SELECT 1 FROM case_docs WHERE tenant_id=? AND case_id=?",
                (r["tenant_id"], r["id"]),
            ).fetchone()
            if exists:
                continue
            rid = "doc_" + uuid.uuid4().hex[:12]
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 FROM case_docs WHERE tenant_id=? AND case_id=?",
                (r["tenant_id"], r["id"]),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO case_docs (id, tenant_id, case_id, filename, doc_text, created_at, seq) "
                "VALUES (?,?,?,?,?,?,?)",
                (rid, r["tenant_id"], r["id"], r["source_doc"],
                 r["description"] or "", r["updated_at"] or _now(), seq),
            )
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def create(
    tenant_id: str,
    title: str,
    description: str = "",
    status: str = "active",
) -> Dict[str, Any]:
    case_id = "case_" + uuid.uuid4().hex[:12]
    now = _now()
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO cases (id, tenant_id, title, description, status, "
            "source_doc, report_text, citations_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_id, tenant_id, title, description, status, "", "", "[]", now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return get(tenant_id, case_id)  # type: ignore[return-value]


def list_cases(tenant_id: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
    """列出案件（按更新时间倒序）。每行附带 report_count / doc_count：
    列表页要显示"几份报告"，以前这里只给案件本体的列，界面上只能显示 0。"""
    conn = _conn()
    try:
        sql = (
            "SELECT c.*, "
            "(SELECT COUNT(*) FROM case_reports r "
            " WHERE r.tenant_id=c.tenant_id AND r.case_id=c.id) AS report_count, "
            "(SELECT COUNT(*) FROM case_docs d "
            " WHERE d.tenant_id=c.tenant_id AND d.case_id=c.id) AS doc_count "
            "FROM cases c WHERE c.tenant_id=?"
        )
        args: List[Any] = [tenant_id]
        if status:
            sql += " AND c.status=?"
            args.append(status)
        rows = conn.execute(sql + " ORDER BY c.updated_at DESC", args).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def get(tenant_id: str, case_id: str) -> Optional[Dict[str, Any]]:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT * FROM cases WHERE tenant_id=? AND id=?",
            (tenant_id, case_id),
        ).fetchone()
        if not row:
            return None
        d = _row_to_dict(row)
        d["reports"] = list_reports(tenant_id, case_id)
        d["docs"] = list_docs(tenant_id, case_id)
        # 与 list_cases 同形：无论从哪个入口拿到案件，都带着这两个计数
        d["report_count"] = len(d["reports"])
        d["doc_count"] = len(d["docs"])
        return d
    finally:
        conn.close()


def update(tenant_id: str, case_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {"title", "description", "status", "source_doc", "report_text", "citations_json"}
    sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not sets:
        return get(tenant_id, case_id)
    sets["updated_at"] = _now()
    cols = ", ".join(f"{k}=?" for k in sets)
    vals = list(sets.values()) + [tenant_id, case_id]
    conn = _conn()
    try:
        cur = conn.execute(
            f"UPDATE cases SET {cols} WHERE tenant_id=? AND id=?", vals
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get(tenant_id, case_id)


def archive(tenant_id: str, case_id: str) -> Optional[Dict[str, Any]]:
    """归档：status 置为 archived。"""
    return update(tenant_id, case_id, status="archived")


def add_report(
    tenant_id: str, case_id: str, report_text: str, citations: Optional[List[Dict]] = None
) -> Optional[Dict[str, Any]]:
    """新增一份咨询报告（追加，不覆盖历史）。同时刷新 cases 上的「最新报告」快照便于兼容。"""
    rid = "rpt_" + uuid.uuid4().hex[:12]
    now = _now()
    cj = json.dumps(citations or [], ensure_ascii=False)
    conn = _conn()
    try:
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM case_reports WHERE tenant_id=? AND case_id=?",
            (tenant_id, case_id),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO case_reports (id, tenant_id, case_id, report_text, citations_json, created_at, seq) "
            "VALUES (?,?,?,?,?,?,?)",
            (rid, tenant_id, case_id, report_text, cj, now, seq),
        )
        conn.execute(
            "UPDATE cases SET report_text=?, citations_json=?, updated_at=? WHERE tenant_id=? AND id=?",
            (report_text, cj, now, tenant_id, case_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get(tenant_id, case_id)


def list_reports(tenant_id: str, case_id: str) -> List[Dict[str, Any]]:
    """返回某案件下的全部报告（按保存时间倒序：最新在前）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, report_text, citations_json, created_at, seq FROM case_reports "
            "WHERE tenant_id=? AND case_id=? ORDER BY seq DESC",
            (tenant_id, case_id),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["citations"] = json.loads(d.get("citations_json") or "[]")
            except (json.JSONDecodeError, TypeError):
                d["citations"] = []
            d.pop("citations_json", None)
            out.append(d)
        return out
    finally:
        conn.close()


def delete_report(tenant_id: str, case_id: str, report_id: str) -> bool:
    """删除某案件下的单份报告（按 tenant_id + case_id + id 三重隔离）。返回是否有行被删。"""
    conn = _conn()
    try:
        cur = conn.execute(
            "DELETE FROM case_reports WHERE tenant_id=? AND case_id=? AND id=?",
            (tenant_id, case_id, report_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def add_doc(
    tenant_id: str, case_id: str, filename: str, doc_text: str
) -> Optional[Dict[str, Any]]:
    """追加一份导入文书（不覆盖历史，也不动 description）。同时刷新 cases.source_doc 为最新文件名，
    便于未升级的老前端回退显示。返回更新后的案件。"""
    rid = "doc_" + uuid.uuid4().hex[:12]
    now = _now()
    conn = _conn()
    try:
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 FROM case_docs WHERE tenant_id=? AND case_id=?",
            (tenant_id, case_id),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO case_docs (id, tenant_id, case_id, filename, doc_text, created_at, seq) "
            "VALUES (?,?,?,?,?,?,?)",
            (rid, tenant_id, case_id, filename, doc_text, now, seq),
        )
        conn.execute(
            "UPDATE cases SET source_doc=?, updated_at=? WHERE tenant_id=? AND id=?",
            (filename, now, tenant_id, case_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get(tenant_id, case_id)


def list_docs(tenant_id: str, case_id: str) -> List[Dict[str, Any]]:
    """返回某案件下的全部导入文书（按保存时间倒序：最新在前）。"""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT id, filename, doc_text, created_at, seq FROM case_docs "
            "WHERE tenant_id=? AND case_id=? ORDER BY seq DESC",
            (tenant_id, case_id),
        ).fetchall()
        return [
            {"id": r["id"], "filename": r["filename"], "doc_text": r["doc_text"],
             "created_at": r["created_at"], "seq": r["seq"]}
            for r in rows
        ]
    finally:
        conn.close()


def delete_doc(tenant_id: str, case_id: str, doc_id: str) -> bool:
    """删除某案件下的单份导入文书（按 tenant_id + case_id + id 三重隔离）。返回是否有行被删。
    删空后顺带清空 cases.source_doc，避免老前端仍显示已删除的文件名。"""
    conn = _conn()
    try:
        cur = conn.execute(
            "DELETE FROM case_docs WHERE tenant_id=? AND case_id=? AND id=?",
            (tenant_id, case_id, doc_id),
        )
        deleted = cur.rowcount > 0
        if deleted and not conn.execute(
            "SELECT 1 FROM case_docs WHERE tenant_id=? AND case_id=?",
            (tenant_id, case_id),
        ).fetchone():
            conn.execute(
                "UPDATE cases SET source_doc='' WHERE tenant_id=? AND id=?",
                (tenant_id, case_id),
            )
        conn.commit()
        return deleted
    finally:
        conn.close()


def save_report(
    tenant_id: str, case_id: str, report_text: str, citations: Optional[List[Dict]] = None
) -> Optional[Dict[str, Any]]:
    """兼容别名：新增一份报告（历史实现仅覆盖单字段，现已改为追加多份）。"""
    return add_report(tenant_id, case_id, report_text, citations)


def delete(tenant_id: str, case_id: str) -> bool:
    """删除案件（按 tenant_id 隔离，防止越权删他人租户数据）。级联清理其下报告与导入文书。返回是否有行被删。"""
    conn = _conn()
    try:
        conn.execute(
            "DELETE FROM case_reports WHERE tenant_id=? AND case_id=?",
            (tenant_id, case_id),
        )
        conn.execute(
            "DELETE FROM case_docs WHERE tenant_id=? AND case_id=?",
            (tenant_id, case_id),
        )
        cur = conn.execute(
            "DELETE FROM cases WHERE tenant_id=? AND id=?",
            (tenant_id, case_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["citations"] = json.loads(d.get("citations_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        d["citations"] = []
    d.pop("citations_json", None)
    return d
