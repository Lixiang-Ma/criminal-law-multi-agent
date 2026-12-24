# -*- coding: utf-8 -*-
"""
客户端 · 桌面外壳启动器

职责：把「API 服务 + 原生窗口」组装成一个可直接启动的桌面客户端。

  1. 选一个可用的本机端口（默认 config.API_PORT，被占用则自动换）；
  2. 立刻拉起原生外壳 ClpShell.exe —— 窗口先出现，停在启动页；
  3. 后台线程启动 REST 服务（绑定 127.0.0.1，不再对外监听），做检索模型预热；
  4. 界面轮询 /health，就绪后自动进入工作台；
  5. 窗口关闭 → 服务随之停掉，不留后台进程。

为什么窗口要先于服务出现：预热（bge-base + bge-reranker）要 20~60 秒，
让用户盯着一个黑框等是最糟的体验。窗口先到，启动页讲清楚"在干什么"。

只监听 127.0.0.1：客户端是单机应用，API 不需要、也不应该暴露给局域网。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[2]

# 外壳退出码（与 desktop/ClpShell.cs 约定）
EXIT_USAGE = 2
EXIT_WEBVIEW2 = 3
EXIT_ALREADY_RUNNING = 4

# 界面等待服务就绪的上限（秒）。预热慢的机器（纯 CPU）可能接近 1 分钟。
STARTUP_TIMEOUT = 300


class ClientError(RuntimeError):
    """客户端无法启动（缺外壳 / 端口占用 / 服务异常）。"""


# --------------------------------------------------------------------------
# 运行环境
# --------------------------------------------------------------------------
def _log_path() -> Path:
    return ROOT / "data" / "logs" / "client.log"


def ensure_stdio() -> None:
    """pythonw.exe 下没有 stdout/stderr，日志底座会往 None 写。
    这里把它们重定向到文件，保证启动失败也有据可查。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(path, "a", encoding="utf-8", buffering=1)
    except Exception:  # noqa: BLE001
        return
    sys.stdout = stream
    sys.stderr = stream


def message_box(text: str, title: str = "刑事法律智能合规平台", error: bool = True) -> None:
    """没有控制台时（双击启动），用系统对话框把失败原因告诉用户。"""
    if sys.stdout is not None and sys.stderr is not None and sys.stdout.isatty():
        print(text, file=sys.stderr)
        return
    try:
        import ctypes

        flags = 0x10 if error else 0x40  # MB_ICONERROR / MB_ICONINFORMATION
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:  # noqa: BLE001
        print(text, file=sys.stderr)


# --------------------------------------------------------------------------
# 端口
# --------------------------------------------------------------------------
def _port_free(port: int) -> bool:
    """端口可用 = 没人监听（connect 失败）且本进程能绑定。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bind:
        try:
            bind.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _default_port_free(port: int) -> bool:
    """默认端口（config.API_PORT）可用才用；被占用就换一个。

    默认端口可能是别的程序占着，也可能是**本客户端的另一个窗口**占着 ——
    后一种情况不需要处理：外壳是单实例的，第二个窗口根本不会起来。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bind:
        try:
            bind.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def pick_port(preferred: Optional[int], default: int) -> int:
    if preferred:
        if not _port_free(preferred):
            raise ClientError(f"端口 {preferred} 已被占用，请换一个（--port）或不指定端口")
        return preferred
    if _default_port_free(default):
        return default
    return _free_port()


# --------------------------------------------------------------------------
# 启动
# --------------------------------------------------------------------------
def _build_shell() -> Path:
    """确保外壳已编译，返回 exe 路径。"""
    sys.path.insert(0, str(ROOT / "desktop"))
    try:
        import build as shell_build  # desktop/build.py
    except ImportError as e:  # noqa: BLE001
        raise ClientError(f"找不到外壳构建脚本 desktop/build.py：{e}") from e
    finally:
        sys.path.pop(0)
    try:
        return shell_build.build()
    except shell_build.BuildError as e:
        raise ClientError(str(e)) from e


def _serve_thread(port: int, origin: str, state: dict, ready: threading.Event,
                  error_file: Path) -> None:
    # 在线程内才导入服务模块：窗口已经先起来了，用户不必等这些 import
    try:
        from app.api import server
        httpd = server.serve(host="127.0.0.1", port=port, blocking=False,
                             allowed_origins=(origin,))
        state["httpd"] = httpd
    except Exception as e:  # noqa: BLE001
        state["error"] = f"{type(e).__name__}: {e}"
        try:
            error_file.write_text(
                f"本机服务启动失败：{state['error']}\n"
                f"端口：127.0.0.1:{port}\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    finally:
        ready.set()
    # 窗口在预热期间就被关掉了：服务起来后立刻收掉
    if state.get("stop") and "httpd" in state:
        _shutdown(state)


def _shutdown(state: dict) -> None:
    httpd = state.get("httpd")
    if httpd is None:
        return
    try:
        httpd.shutdown()
        httpd.server_close()
    except Exception:  # noqa: BLE001
        pass


def launch(port: Optional[int] = None,
           save_dir: Optional[str] = None,
           automation: Optional[str] = None,
           debug: bool = False) -> int:
    """
    启动桌面客户端，阻塞到窗口关闭为止。返回进程退出码。

    port        指定 API 端口；缺省优先 config.API_PORT，被占用自动换
    save_dir    指定后导出文件直接写入该目录（不弹保存对话框），用于自动化验收
    automation  自动化驱动目录（含 driver.js），用于端到端验收与截图
    debug       打开 WebView2 开发者工具
    """
    ensure_stdio()
    import config  # 延迟导入：让窗口尽早出现

    try:
        api_port = pick_port(port, config.API_PORT)
        exe = _build_shell()
    except ClientError as e:
        message_box(str(e))
        return 1

    ui_dir = ROOT / "frontend"
    if not (ui_dir / "index.html").is_file():
        message_box(f"界面资源缺失：{ui_dir / 'index.html'}")
        return 1

    # 界面数据目录（登录态、会话记录、窗口位置）。CLP_PROFILE_DIR 仅供验收测试隔离使用。
    profile = Path(config.resolve_path(
        os.getenv("CLP_PROFILE_DIR", "data/runtime/webview2_profile")))
    profile.mkdir(parents=True, exist_ok=True)
    error_file = Path(config.resolve_path("data/runtime/client_startup_error.txt"))
    error_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        error_file.unlink()
    except FileNotFoundError:
        pass
    log_path = _log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    origin = "http://clp.localhost"
    api_url = f"http://127.0.0.1:{api_port}{config.API_MOUNT_PATH}"
    cmd = [
        str(exe),
        "--api", api_url,
        "--ui", str(ui_dir),
        "--profile", str(profile),
        "--icon", str(ROOT / "desktop" / "app.ico"),
        "--error-file", str(error_file),
        "--log", str(log_path),
    ]
    if save_dir:
        cmd += ["--save-dir", save_dir]
    if automation:
        cmd += ["--automation", automation]
    if debug:
        cmd.append("--debug")

    state: dict = {}
    ready = threading.Event()

    worker = threading.Thread(
        target=_serve_thread, args=(api_port, origin, state, ready, error_file),
        name="clp-api", daemon=True)
    worker.start()

    print(f"启动桌面客户端 …  API {api_url}  （窗口关闭后服务自动停止）", flush=True)
    try:
        proc = subprocess.Popen(cmd, cwd=str(ROOT))
    except OSError as e:
        state["stop"] = True
        message_box(f"无法启动客户端外壳：{e}")
        return 1

    code = 0
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        print("\n收到中断，正在关闭客户端 …", flush=True)
        try:
            proc.terminate()
            code = proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            code = 1
    finally:
        # 窗口关了就不再等：服务线程是守护线程，随本进程一起退出。
        # （预热期间端口尚未绑定，直接退出不会留下悬空监听。）
        state["stop"] = True
        if ready.is_set():
            _shutdown(state)

    if code == EXIT_ALREADY_RUNNING:
        print("客户端已在运行，已切换到该窗口。", flush=True)
        return 0
    if code == EXIT_WEBVIEW2:
        message_box(
            "客户端界面初始化失败。\n\n"
            "本客户端依赖 Microsoft Edge WebView2 运行时：Windows 11 与新版 Edge 已预装；\n"
            "若提示缺失，请安装「Microsoft Edge WebView2 Evergreen Runtime」后重试。")
    elif code == EXIT_USAGE:
        message_box("客户端启动参数不完整，请通过 main.py --app 启动。")
    elif code not in (0,):
        message_box(f"客户端异常退出（退出码 {code}）。\n运行日志：{log_path}")
    return code


def wait_ready(api_url: str, timeout: float = STARTUP_TIMEOUT) -> bool:
    """轮询 /health 直到服务就绪（供脚本 / 自动化使用）。"""
    import json
    import urllib.request

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{api_url}/health", timeout=5) as r:
                body = json.loads(r.read())
                data = body.get("data") or body      # /health 返回裸对象，兼容带信封的写法
                if data.get("graph_ok"):
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.0)
    return False
