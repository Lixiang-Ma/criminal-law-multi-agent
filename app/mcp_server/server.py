# -*- coding: utf-8 -*-
"""
L3 · MCP Server 入口（stdio 传输）

薄适配层：只做 MCP 协议的收发与格式转换，**不含任何业务逻辑**，
业务逻辑全在 registry 注册的工具函数里，保证两种调用方式行为一致。

启动：
    python -m app.mcp_server.server

Claude Desktop / 其他 MCP 宿主的配置示例（cwd 填本机的项目根目录）：
    {
      "mcpServers": {
        "criminal-law-tools": {
          "command": "python",
          "args": ["-m", "app.mcp_server.server"],
          "cwd": "<项目根目录>"
        }
      }
    }

依赖：pip install mcp
"""
from __future__ import annotations

import asyncio
import json
import sys

import config
from app.mcp_server.infra import get_logger
from app.mcp_server.registry import REGISTRY, call_tool, list_tools


def _require_mcp():
    try:
        import mcp  # noqa: F401
        return True
    except ImportError:
        print(
            "[!] 未安装 mcp SDK，无法以 MCP Server 方式启动。\n"
            "    安装：pip install mcp\n"
            "    提示：阶段3 的 LangGraph 也可直接用 "
            "app.mcp_server.registry.call_tool() 进程内调用，无需本 Server。",
            file=sys.stderr,
        )
        return False


async def _serve() -> None:
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import TextContent, Tool

    log = get_logger()

    # 关键：模型加载绝不能发生在请求链路内，否则首个用户必然踩超时（实测已验证）
    from app.rag.warmup import preload

    rep = await asyncio.to_thread(preload)
    log.info("预热完成: %s", rep)

    app = Server(config.MCP_SERVER_NAME)

    @app.list_tools()
    async def _list_tools():
        return [
            Tool(
                name=t["name"],
                description=t["description"],
                inputSchema=t["inputSchema"],
            )
            for t in list_tools()
        ]

    @app.call_tool()
    async def _call_tool(name: str, arguments: dict):
        # 工具是同步 CPU/IO 密集型，放线程池执行，避免阻塞事件循环
        envelope = await asyncio.to_thread(call_tool, name, arguments or {})
        return [
            TextContent(
                type="text",
                text=json.dumps(envelope, ensure_ascii=False, indent=2),
            )
        ]

    log.info("MCP Server '%s' 启动，已注册 %d 个工具: %s",
             config.MCP_SERVER_NAME, len(REGISTRY), list(REGISTRY))

    async with stdio_server() as (read, write):
        await app.run(read, write, app.create_initialization_options())


def main() -> None:
    if not _require_mcp():
        sys.exit(1)
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
