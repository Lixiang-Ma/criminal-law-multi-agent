# -*- coding: utf-8 -*-
"""
桌面客户端 · 端到端验收

在真实的客户端窗口里（WebView2 外壳 + 本机 API）跑完整业务流程：
登录 → 法条检索 → 高风险研判 → 人工复核（修改 / 认可 / 退回）→ 导出 → 保存到案件
→ 类案检索 → 案件管理 → 用户管理 → 系统信息 → 窗口适配 → 权限差异 → 重启后恢复待复核。

用法：
    .venv/Scripts/python.exe tests/verify_client_e2e.py            # 全流程 + 重启恢复
    .venv/Scripts/python.exe tests/verify_client_e2e.py --keep     # 保留产物目录

说明：
  · 走 MOCK 假模型（LLM_MOCK=1 + LLM_MOCK_HIGH_RISK=1），不需要密钥、不产生费用；
  · 登录库 / 案件库 / 检查点 / 界面数据目录全部指向临时目录，不碰正式数据；
  · 驱动脚本是 tests/client_driver.js，只通过界面点按钮、填输入框，不直接调接口；
  · 产物（截图、result.json、auto.log）默认写在系统临时目录，结束后清理。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PY = sys.executable
DRIVER = REPO / "tests" / "client_driver.js"


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_client(work: Path, mode: str, timeout: float) -> dict:
    """启动一次客户端窗口，等它自己跑完并关闭，返回 result.json。"""
    auto = work / f"auto_{mode}"
    auto.mkdir(parents=True, exist_ok=True)
    driver_text = DRIVER.read_text(encoding="utf-8")
    (auto / "driver.js").write_text(f"window.__E2E_MODE__={json.dumps(mode)};\n" + driver_text,
                                    encoding="utf-8")

    env = dict(os.environ)
    env.update({
        "LLM_MOCK": "1",
        "LLM_MOCK_HIGH_RISK": "1",
        "AUTH_DB": str(work / "auth.sqlite"),
        "CASE_DB": str(work / "cases.sqlite"),
        "CHECKPOINT_DB": str(work / "checkpoints.sqlite"),
        "AUTH_SECRET_FILE": str(work / "auth_secret.txt"),
        "CLP_PROFILE_DIR": str(work / "profile"),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    port = _free_port()
    cmd = [PY, str(REPO / "main.py"), "--app", "--mock", "--port", str(port),
           "--save-dir", str(work / "exports"), "--automation", str(auto)]
    started = time.time()
    proc = subprocess.Popen(cmd, cwd=str(REPO), env=env)
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        return {"ok": False, "error": f"客户端在 {timeout:.0f} 秒内没有结束", "results": [], "pageErrors": []}
    elapsed = time.time() - started

    result_file = auto / "result.json"
    if not result_file.is_file():
        return {"ok": False, "error": f"客户端没有产出 result.json（退出码 {code}）",
                "results": [], "pageErrors": [], "exit_code": code}
    out = json.loads(result_file.read_text(encoding="utf-8"))
    out["exit_code"] = code
    out["elapsed"] = round(elapsed, 1)
    out["dir"] = str(auto)
    return out


def _report(title: str, res: dict) -> bool:
    print(f"\n{'=' * 72}\n{title}（{res.get('elapsed', '?')} 秒，退出码 {res.get('exit_code', '?')}）\n{'=' * 72}")
    ok = True
    for r in res.get("results", []):
        mark = "PASS" if r["ok"] else "FAIL"
        if not r["ok"]:
            ok = False
        print(f"  [{mark}] {r['name']}" + (f" — {r['detail']}" if r.get("detail") else ""))
    errs = res.get("pageErrors") or []
    if errs:
        ok = False
        print(f"\n  页面错误 {len(errs)} 条：")
        for e in errs[:20]:
            print("    - " + e.replace("\n", " ")[:400])
    if res.get("error"):
        ok = False
        print(f"\n  失败原因：{res['error']}")
    passed = sum(1 for r in res.get("results", []) if r["ok"])
    print(f"\n  小计：{passed}/{len(res.get('results', []))} 通过，页面错误 {len(errs)} 条")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="桌面客户端端到端验收")
    ap.add_argument("--keep", action="store_true", help="保留产物目录（截图、result.json）")
    ap.add_argument("--mode", choices=["all", "full", "recovery"], default="all")
    ap.add_argument("--timeout", type=float, default=1260,
                    help="单次窗口运行上限（秒）；须大于外壳自带的 20 分钟兜底关闭时间")
    args = ap.parse_args()

    if not DRIVER.is_file():
        print(f"缺少驱动脚本：{DRIVER}")
        return 2

    work = Path(tempfile.mkdtemp(prefix="clp_e2e_"))
    print(f"验收产物目录：{work}")
    ok = True
    try:
        if args.mode in ("all", "full"):
            full = _run_client(work, "full", args.timeout)
            ok = _report("第一轮 · 完整业务流程", full) and ok
        else:
            full = {"ok": True}

        if args.mode in ("all", "recovery") and full.get("ok"):
            rec = _run_client(work, "recovery", args.timeout)
            ok = _report("第二轮 · 重启后恢复待复核", rec) and ok

        if args.keep:
            print(f"\n产物已保留：{work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)

    print("\n结论：" + ("全部通过" if ok else "存在失败项，见上"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
