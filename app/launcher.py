"""InquiryOS app launcher: start, status and stop the local app without Docker.

    python -m app.launcher start [--host 127.0.0.1] [--port 8000] [--foreground] [--open]
    python -m app.launcher status
    python -m app.launcher stop

- Runs the existing FastAPI app (app.main:app) with uvicorn. Nothing new is implemented here.
- Listens on 127.0.0.1 by default, so only this computer can open it.
- Uses the bundled local Jev engine (DECISION_ENGINE_MODE=local_jev) unless the environment
  already sets a mode.
- Stores the SQLite database and the pid file under data/ in the package folder unless
  DATABASE_URL is set.
- Label return stays off by default. If JEV_LABEL_RETURN_URL is not set, the settings page says
  return is not configured and a send does nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
PID_FILE = DATA_DIR / "inquiryos-app.pid"
LOG_FILE = DATA_DIR / "inquiryos-app.log"


def _read_pid() -> dict | None:
    try:
        info = json.loads(PID_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid = info.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    # Make sure the pid still belongs to our uvicorn process, not a reused pid.
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        cmdline = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
        if cmdline and "uvicorn" not in cmdline:
            return None
    except OSError:
        pass
    return info


def _health(url: str) -> dict | None:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/v1/health", timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _label_return_note() -> str:
    if (os.environ.get("JEV_LABEL_RETURN_URL") or "").strip():
        return "标签回传：已设置收集地址；回传仍默认关闭，只有同意并主动发送时才会发送。"
    return "标签回传：未配置收集地址（JEV_LABEL_RETURN_URL 未设置）。回传不可用，不会发送任何数据。"


def cmd_start(args: argparse.Namespace) -> int:
    running = _read_pid()
    if running:
        print(f"InquiryOS app 已在运行：{running.get('url')}（pid {running['pid']}）。先运行 stop 再重新启动。")
        return 1
    host = args.host
    port = args.port
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"
    if _health(url) is not None:
        print(f"{url} 已有服务在响应，换一个端口：--port <端口>。")
        return 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("DECISION_ENGINE_MODE", "local_jev")
    env.setdefault("DATABASE_URL", "sqlite:///./data/inquiry_intelligence.db")
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", host, "--port", str(port)]
    if args.foreground:
        print(f"InquiryOS app 启动中：{url}  （按 Ctrl+C 停止）")
        print(_label_return_note())
        if args.open:
            webbrowser.open(url)
        try:
            return subprocess.call(cmd, cwd=str(ROOT), env=env)
        except KeyboardInterrupt:
            return 0
    log = open(LOG_FILE, "ab")
    proc = subprocess.Popen(
        cmd, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, start_new_session=True,
    )
    PID_FILE.write_text(json.dumps({"pid": proc.pid, "url": url, "started_at": time.time()}), encoding="utf-8")
    for _ in range(60):
        if proc.poll() is not None:
            PID_FILE.unlink(missing_ok=True)
            print(f"启动失败，日志见 {LOG_FILE}")
            return 1
        health = _health(url)
        if health is not None:
            print(f"InquiryOS app 已启动：{url}  （pid {proc.pid}）")
            print(f"决策引擎：{health.get('decision_engine_mode')}；数据库：{health.get('database')}")
            print(_label_return_note())
            print("停止：python -m app.launcher stop")
            if args.open:
                webbrowser.open(url)
            return 0
        time.sleep(0.5)
    print(f"启动超时，日志见 {LOG_FILE}")
    return 1


def cmd_status(_: argparse.Namespace) -> int:
    info = _read_pid()
    if not info:
        print("InquiryOS app 未在运行。")
        return 3
    health = _health(info.get("url", ""))
    print(f"InquiryOS app 正在运行：{info.get('url')}（pid {info['pid']}），健康检查：{'ok' if health else '无响应'}")
    print(_label_return_note())
    return 0


def cmd_stop(_: argparse.Namespace) -> int:
    info = _read_pid()
    if not info:
        PID_FILE.unlink(missing_ok=True)
        print("InquiryOS app 未在运行。")
        return 0
    pid = info["pid"]
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for _ in range(40):
        if _read_pid() is None:
            break
        time.sleep(0.25)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    PID_FILE.unlink(missing_ok=True)
    print(f"InquiryOS app 已停止（pid {pid}）。本地数据保留在 data/ 中。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.launcher", description="InquiryOS app 本地启动器")
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start", help="启动本地 app（默认后台运行）")
    p_start.add_argument("--host", default=os.environ.get("APP_HOST", "127.0.0.1"))
    p_start.add_argument("--port", type=int, default=int(os.environ.get("APP_PORT", "8000")))
    p_start.add_argument("--foreground", action="store_true", help="在前台运行，Ctrl+C 停止")
    p_start.add_argument("--open", action="store_true", help="启动后打开浏览器")
    sub.add_parser("status", help="查看是否在运行")
    sub.add_parser("stop", help="停止后台运行的 app")
    args = parser.parse_args(argv)
    return {"start": cmd_start, "status": cmd_status, "stop": cmd_stop}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
