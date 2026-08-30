# -*- coding: utf-8 -*-
"""
SQLite 连接工厂（全库统一的并发配置）

背景 —— 本项目坚持零依赖，三个库全部用标准库 sqlite3：
    auth.sqlite         用户 / 租户
    cases.sqlite        案件管理
    checkpoints.sqlite  LangGraph 会话检查点

它们都跑在 ThreadingHTTPServer 之下，每个 HTTP 请求一个线程，写操作天然并发。
sqlite3 的默认行为对这种场景极不友好：

  1) 默认 journal_mode=DELETE：写事务会独占整库，读也会被阻塞；
  2) 默认 busy_timeout=0：一旦拿不到写锁，**立刻**抛
     `sqlite3.OperationalError: database is locked`，不做任何重试。

只要并发写就必炸，而且是压测才暴露的偶发错误。修法是每条连接建立后立即执行：

    PRAGMA journal_mode = WAL      # 单写多读，读不阻塞写
    PRAGMA busy_timeout = 5000     # 抢锁失败自动重试 5s，而不是直接报错
    PRAGMA synchronous = NORMAL    # WAL 下的推荐档位

以前这套 PRAGMA 散落在各模块里、且各写各的（case_store 设了 WAL 但漏了
busy_timeout，auth 两个都漏，builder 是裸连接），本模块把它收敛为唯一入口。

注意 WAL 的两个前提：
  - 库文件必须在本地盘。放在 NFS / 网络共享盘上 WAL 不可用，此时可用
    环境变量 SQLITE_JOURNAL_MODE=DELETE 退回旧模式（并发能力下降）。
  - journal_mode 是**持久属性**，写进库文件本身，只需设置一次即生效；
    busy_timeout 则是**连接级**的，每条新连接都必须重设。
"""
from __future__ import annotations

import os
import sqlite3
from typing import Optional

import config

__all__ = ["connect", "apply_pragmas"]


def apply_pragmas(conn: sqlite3.Connection, *, foreign_keys: bool = False) -> None:
    """
    对已建立的连接施加统一 PRAGMA。

    对外单独暴露，是为了兼容那些「连接由第三方库创建」的场景
    （例如 LangGraph SqliteSaver 自己 connect 出来的连接）。

    单条 PRAGMA 失败不应导致服务起不来（只读盘、网络盘等），因此逐条 try。
    """
    timeout_ms = int(getattr(config, "SQLITE_BUSY_TIMEOUT_MS", 5000))
    journal = str(getattr(config, "SQLITE_JOURNAL_MODE", "WAL")).upper()
    sync = str(getattr(config, "SQLITE_SYNCHRONOUS", "NORMAL")).upper()

    # busy_timeout 放在最前：后续 PRAGMA 本身也可能撞锁。
    for stmt in (
        f"PRAGMA busy_timeout = {timeout_ms}",
        f"PRAGMA journal_mode = {journal}",
        f"PRAGMA synchronous = {sync}",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.Error:
            # 例如网络盘不支持 WAL —— 降级运行，不阻断启动。
            pass

    if foreign_keys:
        try:
            conn.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            pass


def connect(
    db_path: str,
    *,
    foreign_keys: bool = False,
    row_factory: Optional[type] = sqlite3.Row,
) -> sqlite3.Connection:
    """
    建立一条已配置好并发参数的 SQLite 连接。

    参数：
        db_path       库文件路径，父目录不存在时自动创建
        foreign_keys  是否开启外键约束（auth 库需要，其余库不需要）
        row_factory   行工厂，默认 sqlite3.Row（可按列名取值）

    连接均为 check_same_thread=False：本项目的连接会跨线程使用，
    并发安全由 WAL + busy_timeout + 上层锁共同保证。
    """
    parent = os.path.dirname(db_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    conn = sqlite3.connect(
        db_path,
        check_same_thread=False,
        timeout=int(getattr(config, "SQLITE_BUSY_TIMEOUT_MS", 5000)) / 1000.0,
    )
    if row_factory is not None:
        conn.row_factory = row_factory
    apply_pragmas(conn, foreign_keys=foreign_keys)
    return conn
