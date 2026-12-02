#!/usr/bin/env python3
"""一键复现脚本：自动完成「启动 server → 压测 → 汇总 → 清理」全流程。

跨平台（macOS / Linux / Windows），只依赖 Python 标准库本身；
server.py 只用标准库，client.py 需要的 aiohttp/orjson 由仓库环境提供。

用法（在仓库根目录或本目录均可）：
  python3 reproduce.py                 # macOS / Linux
  py -3 reproduce.py                   # Windows（或 python reproduce.py）

退出码语义与 client.py 保持一致：
  0 = 未观察到一致性/可用性异常（对本起点项目来说反而意外）
  1 = 观察到异常 —— 对本起点项目这是【预期现象】，表示复现成功，不算脚本失败
  2 = 复现流程本身失败（服务起不来、依赖缺失、端口被占用等），请按输出排查
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent.parent
SERVER_PY = BASE_DIR / "server.py"
CLIENT_PY = BASE_DIR / "client.py"

DB_GLOBS = ["seat.db", "seat.db-journal", "seat.db-wal", "seat.db-shm"]
LOG_FILES = ["server.log"]

READY_TIMEOUT_SEC = 20.0
SHUTDOWN_TIMEOUT_SEC = 6.0


def info(msg: str) -> None:
    print(f"[reproduce] {msg}", flush=True)


def err(msg: str) -> None:
    print(f"[reproduce] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# 运行环境探测
# ---------------------------------------------------------------------------

def venv_python() -> Path | None:
    """仓库 .venv 里的 python（uv sync 的产物，macOS/Linux 与 Windows 布局都覆盖）。"""
    candidates = [
        REPO_ROOT / ".venv" / "bin" / "python",          # macOS / Linux
        REPO_ROOT / ".venv" / "Scripts" / "python.exe",  # Windows
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return None


def find_on_path(name: str) -> str | None:
    return shutil.which(name)


def resolve_client_runner() -> tuple[list[str], str]:
    """决定如何运行 client.py。返回 (命令前缀, 来源说明)。

    优先级：
      1. 环境变量 BOOTSTRAP_PYTHON 指定的解释器（学生自救通道）
      2. 仓库 .venv 里的 python（uv sync 已经装好的环境，最稳妥）
      3. uv run（没有 .venv 时让 uv 自动同步环境）
      4. 当前解释器 sys.executable（全局环境，依赖得自己装好）
    """
    override = os.environ.get("BOOTSTRAP_PYTHON")
    if override:
        return [override, str(CLIENT_PY)], f"BOOTSTRAP_PYTHON={override}"

    vp = venv_python()
    if vp is not None:
        return [str(vp), str(CLIENT_PY)], f"仓库虚拟环境 {vp}"

    uv = find_on_path("uv")
    if uv:
        # uv 需要在仓库根目录运行才能找到 pyproject.toml 并自动同步环境
        return [uv, "run", str(CLIENT_PY)], "uv run（自动同步依赖）"

    return [sys.executable, str(CLIENT_PY)], f"当前解释器 {sys.executable}"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def http_get_json(url: str, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        pass
    return None


def clean_artifacts() -> list[str]:
    removed = []
    for name in DB_GLOBS + LOG_FILES:
        path = BASE_DIR / name
        if path.exists():
            try:
                path.unlink()
                removed.append(name)
            except OSError as exc:
                err(f"清理 {name} 失败：{exc}")
    return removed


def wait_ready(base_url: str, proc: subprocess.Popen, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    url = base_url + "/api/v1/dbstats"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False  # 服务进程已退出
        if http_get_json(url, timeout=1.5) is not None:
            return True
        time.sleep(0.2)
    return False


def stop_server(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=SHUTDOWN_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            pass


# ---------------------------------------------------------------------------
# 结果汇总
# ---------------------------------------------------------------------------

def parse_client_report(output: str) -> dict:
    """从 client.py 的中文报告里提取关键数字。解析失败时留 None。"""
    out: dict = {}

    m = re.search(r"超卖核对\s*:\s*成功响应\s*(\d+)\s*个；同一座位被多个用户成功锁定\s*(\d+)\s*个（多卖出\s*(\d+)\s*张）", output)
    if m:
        out["success_responses"] = int(m.group(1))
        out["duplicated_seats"] = int(m.group(2))
        out["oversold_tickets"] = int(m.group(3))

    m = re.search(r"sqlite/5xx 约\s*(\d+)\s*次；identity 503 共\s*(\d+)\s*次", output)
    if m:
        out["client_sqlite_5xx"] = int(m.group(1))
        out["client_503"] = int(m.group(2))

    m = re.search(r"已占用\s*(\d+)\s*个，status<0 有\s*(\d+)\s*个", output)
    if m:
        out["occupied"] = int(m.group(1))
        out["negative_status"] = int(m.group(2))

    m = re.search(r"lock 结果\s*:\s*200=(\d+)\s*409=(\d+)\s*500=(\d+)\s*503=(\d+)", output)
    if m:
        out["lock_200"] = int(m.group(1))
        out["lock_409"] = int(m.group(2))
        out["lock_500"] = int(m.group(3))
        out["lock_503"] = int(m.group(4))

    # 「database is locked」在错误明细里的原始出现次数（client 端视角）
    out["client_locked_mentions"] = len(re.findall(r"database is locked", output, re.IGNORECASE))
    return out


def summarize(report: dict, dbstats: dict | None, server_log: str) -> str:
    lines = []
    lines.append("")
    lines.append("================ 一键复现汇总 ================")

    # ---- 故障一：超卖 ----
    lines.append("【故障一 · 超卖 / 数据一致性】")
    if report.get("duplicated_seats") is not None:
        dup = report["duplicated_seats"]
        extra = report.get("oversold_tickets", 0)
        neg = report.get("negative_status")
        lines.append(f"  同一座位被多个用户成功锁定：{dup} 个座位（多卖出 {extra} 张）")
        if neg is not None:
            lines.append(f"  复核时 status<0 的座位：{neg} 个（已占用 {report.get('occupied', '?')} 个）")
        lines.append("  → 超卖复现" + ("成功 ✅" if (dup or (neg or 0) > 0)
                     else "本次未直接命中（时序敏感的概率现象，多跑几轮常会命中）"))
    else:
        lines.append("  （未解析到 client 超卖核对行，请查看上方原始输出）")

    # ---- 故障二：sqlite 并发 ----
    lines.append("【故障二 · sqlite 并发 / database is locked】")
    c5xx = report.get("client_sqlite_5xx")
    srv_lock = dbstats.get("locked_errors") if dbstats else None
    log_lock = len(re.findall(r"sqlite busy", server_log))
    if c5xx is not None:
        lines.append(f"  client 观察到 sqlite/5xx 约 {c5xx} 次（lock_500={report.get('lock_500', '?')}）")
    if srv_lock is not None:
        lines.append(f"  服务端 locked_errors 计数：{srv_lock}（server.log 中 sqlite busy 记录 {log_lock} 行）")
    elif log_lock:
        lines.append(f"  server.log 中 sqlite busy 记录 {log_lock} 行")
    hit = (c5xx or 0) > 0 or (srv_lock or 0) > 0 or log_lock > 0
    lines.append("  → sqlite 锁冲突复现" + ("成功 ✅" if hit else "未观察到"))

    # ---- 故障三：watchdog 回收 / 503 ----
    lines.append("【故障三 · watchdog 回收 / identity 503】")
    rec = dbstats.get("snapshot_recycled") if dbstats else None
    u503 = dbstats.get("unavailable_503") if dbstats else None
    c503 = report.get("client_503")
    log_wd = len(re.findall(r"watchdog recycled", server_log))
    if rec is not None:
        lines.append(f"  服务端快照回收 {rec} 次、unavailable_503 计数 {u503}（server.log 回收记录 {log_wd} 行）")
    elif log_wd:
        lines.append(f"  server.log 中 watchdog 回收记录 {log_wd} 行")
    if c503 is not None:
        lines.append(f"  client 观察到 identity 503 共 {c503} 次")
    hit3 = (rec or 0) > 0 or (u503 or 0) > 0 or (c503 or 0) > 0 or log_wd > 0
    lines.append("  → watchdog/503 复现" + ("成功 ✅" if hit3 else "未观察到"))

    lines.append("")
    lines.append("提示：复现出异常 = 起点项目的预期现象，退出码 1 不算脚本失败；")
    lines.append("      退出码 0 反而说明故障没复现出来（或你已经修好了它）。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="一键复现 bootstrap 起点项目的并发故障（自动起停服务并清理产物）",
        epilog="退出码：0=未观察到异常；1=观察到异常（预期现象，复现成功）；2=复现流程本身失败")
    p.add_argument("--port", type=int, default=19120)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--seats", type=int, default=300)
    p.add_argument("--users", type=int, default=300)
    p.add_argument("--concurrency", type=int, default=300)
    p.add_argument("--delay-ms", type=int, default=100)
    p.add_argument("--duration-sec", type=float, default=90.0)
    p.add_argument("--keep-artifacts", action="store_true",
                   help="保留 seat.db/server.log 等运行产物（默认复现结束后清理）")
    return p.parse_args(argv)


def main() -> int:
    args = parse_args()
    base_url = f"http://{args.host}:{args.port}"

    info(f"工作目录: {BASE_DIR}")

    # 0. 端口冲突预检
    if port_in_use(args.port, args.host):
        err(f"端口 {args.port} 已被占用——请先停掉旧的 server（或换 --port）")
        return 2

    # 1. 预清理：座位池只减不增，必须用全新库复现
    removed = clean_artifacts()
    if removed:
        info(f"已清理旧产物: {', '.join(removed)}")

    # 2. 决定 client 运行方式
    client_cmd, runner_desc = resolve_client_runner()
    info(f"client 运行方式: {runner_desc}")

    server_proc: subprocess.Popen | None = None
    client_exit = None
    client_output = ""
    dbstats = None
    try:
        # 3. 启动 server（纯标准库，用当前解释器即可）
        server_cmd = [sys.executable, str(SERVER_PY),
                      "--port", str(args.port), "--host", args.host,
                      "--seats", str(args.seats)]
        info(f"启动 server: {' '.join(server_cmd)}")
        server_proc = subprocess.Popen(
            server_cmd,
            cwd=str(BASE_DIR),
            stdout=subprocess.DEVNULL,   # 访问日志已写入 server.log，不刷屏
            stderr=subprocess.DEVNULL,
        )

        # 4. 等待就绪
        info("等待 server 就绪 ...")
        if not wait_ready(base_url, server_proc, READY_TIMEOUT_SEC):
            if server_proc.poll() is not None:
                err(f"server 启动后自行退出（退出码 {server_proc.returncode}），请查看 server.log")
            else:
                err(f"server 在 {READY_TIMEOUT_SEC}s 内未就绪")
            return 2
        info("server 已就绪")

        # 5. 运行压测 client（实时透传输出，同时收集用于汇总解析）
        full_cmd = client_cmd + [
            "--base-url", base_url,
            "--users", str(args.users),
            "--concurrency", str(args.concurrency),
            "--delay-ms", str(args.delay_ms),
            "--duration-sec", str(args.duration_sec),
        ]
        info(f"运行压测: {' '.join(full_cmd)}")
        info("---- client 输出开始 ----")
        proc = subprocess.Popen(
            full_cmd,
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        chunks: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="", flush=True)
            chunks.append(line)
        client_exit = proc.wait()
        client_output = "".join(chunks)
        info("---- client 输出结束 ----")

        if client_exit == 2:
            err("client 因缺少依赖等原因未能运行（退出码 2）——请先在仓库根目录执行 uv sync")
            return 2
        if client_exit is None or client_exit < 0 or client_exit == 130:
            err(f"client 被中断（退出码 {client_exit}）")
            return 2

        # 6. 收集服务端证据（趁 server 还活着读 dbstats）
        dbstats = http_get_json(base_url + "/api/v1/dbstats", timeout=3.0)
    finally:
        # 7. 停 server
        if server_proc is not None:
            stop_server(server_proc)
            info("server 已停止")

    # 8. 读取 server.log（在清理前）
    server_log = ""
    log_path = BASE_DIR / "server.log"
    if log_path.exists():
        try:
            server_log = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass

    # 9. 汇总
    report = parse_client_report(client_output)
    print(summarize(report, dbstats, server_log), flush=True)

    # 10. 清理产物
    if args.keep_artifacts:
        info("--keep-artifacts 已指定：保留 seat.db/server.log 供复盘")
    else:
        removed = clean_artifacts()
        info(f"已清理运行产物: {', '.join(removed) if removed else '（无）'}")

    # 11. 退出码与 client 语义一致：client 已经按「是否观察到异常」给出 0/1，直接沿用
    final_exit = client_exit if client_exit is not None else 2
    if final_exit == 1:
        info("退出码 1 = 观察到异常 —— 对本起点项目这是预期现象，复现成功 ✅")
    elif final_exit == 0:
        info("退出码 0 = 未观察到异常（对未修复的起点项目来说反而意外，建议检查是否真跑满了并发）")
    return final_exit


if __name__ == "__main__":
    sys.exit(main())
