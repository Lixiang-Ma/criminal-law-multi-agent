# -*- coding: utf-8 -*-
"""
编译桌面客户端外壳（desktop/bin/ClpShell.exe）。

只用 Windows 自带的 .NET Framework 4.x 编译器（csc.exe），不安装任何东西：
  · C# 源码      desktop/ClpShell.cs
  · 应用清单     desktop/app.manifest（Per-Monitor V2 高 DPI 感知）
  · 图标         desktop/app.ico（make_icon.py 生成）
  · WebView2 SDK desktop/bin/ 下三个微软签名程序集

WebView2 SDK 的三个程序集缺失时，会到本机常见位置找一份拷贝过来
（Office 自带副本 / NuGet 缓存）。SDK 只是编译期依赖 + 一个 x64 加载器，
真正的浏览器内核用的是系统已装的 Microsoft Edge WebView2 运行时。

运行：  ./.venv/Scripts/python.exe desktop/build.py
        ./.venv/Scripts/python.exe desktop/build.py --force
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BIN = HERE / "bin"
EXE = BIN / "ClpShell.exe"
SOURCE = HERE / "ClpShell.cs"
MANIFEST = HERE / "app.manifest"
ICON = HERE / "app.ico"

SDK_DLLS = (
    "Microsoft.Web.WebView2.Core.dll",
    "Microsoft.Web.WebView2.WinForms.dll",
    "WebView2Loader.dll",
)


class BuildError(RuntimeError):
    """构建失败（缺编译器 / 缺 SDK / 编译报错）。"""


def find_csc() -> Path:
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    csc = windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not csc.exists():
        raise BuildError(
            f"未找到 .NET Framework 4.x 编译器：{csc}\n"
            "请启用 Windows 功能「.NET Framework 4.8」或安装 Visual Studio Build Tools。"
        )
    return csc


def _office_candidates(name: str) -> List[Path]:
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    office = pf / "Microsoft Office" / "root" / "Office16"
    return [
        # Office 自带：托管程序集为 IL-only，WebView2Loader.dll 为 x64 原生
        office / "ADDINS" / "Microsoft Power Query for Excel Integrated" / "bin" / name,
        office / name,
    ]


def _nuget_candidates(name: str) -> List[Path]:
    pkg = Path.home() / ".nuget" / "packages" / "microsoft.web.webview2"
    if not pkg.is_dir():
        return []
    out: List[Path] = []
    for ver in sorted(pkg.iterdir(), reverse=True):
        out.append(ver / "lib" / "net45" / name)
        out.append(ver / "runtimes" / "win-x64" / "native" / name)
    return out


def find_sdk_dll(name: str) -> Optional[Path]:
    """在本机常见位置找 WebView2 SDK 程序集（只取微软签名的官方副本）。"""
    for cand in _office_candidates(name) + _nuget_candidates(name):
        if cand.is_file():
            return cand
    return None


def ensure_sdk() -> None:
    BIN.mkdir(parents=True, exist_ok=True)
    for name in SDK_DLLS:
        target = BIN / name
        if target.is_file():
            continue
        src = find_sdk_dll(name)
        if src is None:
            raise BuildError(
                f"缺少 {name}。请安装 Microsoft.Web.WebView2 NuGet 包，"
                f"或把该文件放到 {BIN}"
            )
        shutil.copy2(src, target)
        print(f"  copy  {src} -> {target}")


def ensure_icon() -> None:
    if ICON.is_file():
        return
    try:
        subprocess.run([sys.executable, str(HERE / "make_icon.py")], check=True)
    except Exception as e:  # noqa: BLE001 — 图标只是锦上添花，失败不阻断编译
        print(f"  图标生成失败（忽略）：{e}")


def is_up_to_date() -> bool:
    if not EXE.is_file():
        return False
    exe_mtime = EXE.stat().st_mtime
    inputs = [SOURCE, MANIFEST, ICON] + [BIN / n for n in SDK_DLLS]
    return all(p.is_file() and p.stat().st_mtime <= exe_mtime for p in inputs)


def build(force: bool = False) -> Path:
    """确保外壳已编译，返回 exe 路径。已是最新的则直接跳过。"""
    if not force and is_up_to_date():
        return EXE
    print("编译桌面客户端外壳 …")
    csc = find_csc()
    ensure_sdk()
    ensure_icon()
    BIN.mkdir(parents=True, exist_ok=True)
    args = [
        str(csc), "-nologo", "-target:winexe", "-platform:x64", "-optimize+",
        f"-out:{EXE}",
        f"-win32manifest:{MANIFEST}",
        "-r:System.Windows.Forms.dll", "-r:System.Drawing.dll",
        "-r:System.Web.Extensions.dll",
        f"-r:{BIN / SDK_DLLS[0]}", f"-r:{BIN / SDK_DLLS[1]}",
        str(SOURCE),
    ]
    if ICON.is_file():
        args.insert(5, f"-win32icon:{ICON}")
    proc = subprocess.run(args, capture_output=True)
    out = _decode(proc.stdout) + _decode(proc.stderr)
    out = out.strip()
    if out:
        print(out)
    if proc.returncode != 0 or not EXE.is_file():
        raise BuildError(f"编译失败（exit {proc.returncode}）")
    print(f"  built {EXE}")
    return EXE


def _decode(raw: Optional[bytes]) -> str:
    """编译器输出可能是 UTF-8，也可能是中文 Windows 的 ANSI 代码页（GBK）。"""
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        import locale

        return raw.decode(locale.getpreferredencoding(False) or "gbk", errors="replace")


def _utf8_console() -> None:
    """控制台按 UTF-8 输出（errors=replace），避免中文 Windows 下打印编译器信息时报错。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — 已被重定向到文件等情况下无需处理
            pass


def main() -> int:
    _utf8_console()
    ap = argparse.ArgumentParser(description="编译桌面客户端外壳")
    ap.add_argument("--force", action="store_true", help="即使已是最新也重新编译")
    args = ap.parse_args()
    try:
        build(force=args.force)
    except BuildError as e:
        print(f"[构建失败] {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
