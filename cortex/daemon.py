#!/usr/bin/env python3
"""
mimosad — Mimosa Server 进程守护器。

功能:
  1. 崩溃自动重启 (指数退避, 最大重试限制)
  2. /health 端点健康检查 (假死检测)
  3. 优雅停机 (SIGTERM → uvicorn shutdown → 等待 → SIGKILL)
  4. PID 文件管理 (防止重复启动)
  5. 日志轮转 (按大小, 保留 N 份)
  6. 子命令: start / stop / restart / status

用法:
  python cortexd.py start          # 前台启动 (带 watchdog)
  python cortexd.py start --daemon # 后台守护
  python cortexd.py stop           # 优雅停机
  python cortexd.py restart        # 重启
  python cortexd.py status         # 查看状态
"""

from __future__ import annotations

import argparse
import atexit
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

# ── 配置 ──

BASE_DIR = Path(__file__).resolve().parent.parent  # cortex/ → project root
PID_DIR = BASE_DIR / ".cortex"
PID_FILE = PID_DIR / "cortexd.pid"
CHILD_PID_FILE = PID_DIR / "server.pid"
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "cortexd.log"
SERVER_LOG = LOG_DIR / "server.log"

PORT = int(os.environ.get("PORT", 8000))
HEALTH_URL = f"http://127.0.0.1:{PORT}/health"
HEALTH_TIMEOUT = 5          # 秒 (请求最大等待时间)
HEALTH_INTERVAL = 30        # 健康检查间隔 (秒)
HEALTH_MAX_FAILURES = 3     # 连续失败 N 次判定假死 (1.5分钟无响应才杀)

MAX_RESTARTS = 20           # 总重启上限
RESTART_BACKOFF_BASE = 2    # 指数退避基数 (秒)
RESTART_BACKOFF_MAX = 60    # 退避上限 (秒)
RESTART_WINDOW = 600        # 重置计数器的窗口 (秒), 10分钟内没崩就清零

GRACEFUL_TIMEOUT = 10       # 优雅停机等待秒数
LOG_MAX_BYTES = 10 * 1024 * 1024   # 10MB
LOG_BACKUP_COUNT = 5

# ── 日志 ──

def setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("cortexd")
    logger.setLevel(logging.INFO)

    # 轮转文件
    fh = RotatingFileHandler(
        str(LOG_FILE),
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    fh.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    logger.addHandler(fh)

    # 控制台
    ch = logging.StreamHandler()
    ch.setFormatter(logging.Formatter(
        "\033[36m%(asctime)s\033[0m [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    ))
    logger.addHandler(ch)
    return logger


log = setup_logging()

# ── PID 管理 ──

def write_pid(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(pid))


def read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def remove_pid(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def im_channel_configured(kind: str) -> bool:
    d = BASE_DIR / kind
    return (d / ".env").is_file() and (d / "package.json").is_file()


def any_im_channel_needs_revive() -> bool:
    for kind, pid_name in (("feishu", "feishu.pid"), ("wechat", "wechat.pid")):
        if not im_channel_configured(kind):
            continue
        pid = read_pid(LOG_DIR / pid_name)
        if pid is None or not is_alive(pid):
            return True
    return False


def ensure_im_channels() -> None:
    """主服务健康时补齐飞书/微信（仅当 pid 缺失或进程已死）。"""
    if not any_im_channel_needs_revive():
        return
    start_sh = BASE_DIR / "start.sh"
    if not start_sh.is_file():
        return
    shell = shutil.which("bash") or "/bin/bash"
    log.warning("IM Channel 未运行或已退出，执行 %s channels", start_sh)
    try:
        env = os.environ.copy()
        home = env.get("HOME") or os.path.expanduser("~")
        env.setdefault("HOME", home)
        # launchd / 子 shell 常见 PATH 过短，导致找不到 node / bash
        extra = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/opt/homebrew/sbin"
        env["PATH"] = f"{extra}:{env.get('PATH', '')}".rstrip(":")
        env.setdefault("NVM_DIR", os.path.join(home, ".nvm"))
        r = subprocess.run(
            [shell, str(start_sh), "channels"],
            cwd=str(BASE_DIR),
            timeout=120,
            env=env,
        )
        if r.returncode != 0:
            log.error("start.sh channels 退出码 %d", r.returncode)
    except subprocess.TimeoutExpired:
        log.error("start.sh channels 超时")
    except OSError as e:
        log.error("start.sh channels 失败: %s", e)


# ── 健康检查 ──

def health_check() -> bool:
    """GET /health, 成功返回 True."""
    try:
        req = urllib.request.Request(HEALTH_URL, method="GET")
        with urllib.request.urlopen(req, timeout=HEALTH_TIMEOUT) as resp:
            return resp.status == 200
    except (OSError, ConnectionError, TimeoutError, urllib.error.URLError):
        return False


# ── 服务器进程管理 ──

def build_server_cmd() -> list[str]:
    """构建启动命令, 优先用 uv, 否则直接 python."""
    uv = _find_uv()
    if uv:
        return [uv, "run", "python", "server.py"]
    python = sys.executable or "python3"
    return [python, "server.py"]


def _find_uv() -> str | None:
    """查找 uv 可执行文件."""
    for path in [
        os.path.expanduser("~/.local/bin/uv"),
        os.path.expanduser("~/.cargo/bin/uv"),
        "/usr/local/bin/uv",
    ]:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    # PATH 搜索
    for d in os.environ.get("PATH", "").split(":"):
        p = os.path.join(d, "uv")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def start_server(server_log_path: Path) -> subprocess.Popen:
    """启动 server.py 子进程."""
    # 先清理端口上的残留进程 (kill -9 后可能有孤儿进程)
    cleanup_port()
    server_log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fd = open(str(server_log_path), "a", encoding="utf-8")
    cmd = build_server_cmd()
    log.info("启动服务器: %s", " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        stdout=log_fd,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid if hasattr(os, "setsid") else None,
    )
    write_pid(CHILD_PID_FILE, proc.pid)
    log.info("服务器 PID: %d", proc.pid)
    return proc


def cleanup_port() -> None:
    """清理端口上的残留进程, 防止 Address already in use."""
    try:
        result = subprocess.run(
            ["lsof", "-ti", f":{PORT}"],
            capture_output=True, text=True, timeout=5,
        )
        pids = result.stdout.strip().split()
        for pid_str in pids:
            try:
                pid = int(pid_str)
                log.info("清理端口 %d 上的残留进程 PID %d", PORT, pid)
                os.kill(pid, signal.SIGTERM)
            except (ValueError, OSError):
                pass
        if pids:
            time.sleep(1)
            # 二次检查 — 还没退的强制杀
            for pid_str in pids:
                try:
                    pid = int(pid_str)
                    if is_alive(pid):
                        os.kill(pid, signal.SIGKILL)
                except (ValueError, OSError):
                    pass
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("cleanup_port 出错 (可忽略): %s", e)


def stop_process(pid: int, label: str = "process") -> bool:
    """优雅停止进程: SIGTERM → 等待 → SIGKILL."""
    if not is_alive(pid):
        return True
    log.info("发送 SIGTERM 到 %s (PID %d)...", label, pid)
    try:
        os.kill(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        return True

    deadline = time.monotonic() + GRACEFUL_TIMEOUT
    while time.monotonic() < deadline:
        if not is_alive(pid):
            log.info("%s (PID %d) 已优雅退出", label, pid)
            return True
        time.sleep(0.3)

    # 强制杀
    log.warning("%s (PID %d) 未在 %ds 内退出, 发送 SIGKILL", label, pid, GRACEFUL_TIMEOUT)
    try:
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.5)
    except (OSError, ProcessLookupError):
        pass
    return not is_alive(pid)


# ── Watchdog 主循环 ──

def watchdog_loop() -> None:
    """核心 watchdog: 启动服务器, 监控健康, 崩溃重启."""
    restart_count = 0
    last_healthy_at = time.monotonic()
    server_proc: subprocess.Popen | None = None
    running = True

    def handle_signal(signum, _frame):
        nonlocal running
        sig_name = signal.Signals(signum).name
        log.info("收到信号 %s, 开始关闭...", sig_name)
        running = False

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    while running:
        # 启动服务器
        server_proc = start_server(SERVER_LOG)
        health_failures = 0
        start_time = time.monotonic()
        last_check_at = 0.0  # 立即触发第一次 (宽限后)

        # 主进程已起：等 /health 就绪后尽快对齐 IM（不依赖首轮 30s 定时）
        for _ in range(20):
            if not running:
                break
            if health_check():
                ensure_im_channels()
                break
            time.sleep(1)

        while running:
            # ① 每秒检查进程是否还活着 (kill -9 后 1 秒内发现)
            retcode = server_proc.poll()
            if retcode is not None:
                log.warning("服务器进程退出, exit code: %d", retcode)
                remove_pid(CHILD_PID_FILE)
                break

            # ② 健康检查 (按间隔, 启动宽限 15 秒内跳过)
            now = time.monotonic()
            in_grace = (now - start_time) < 15
            due_for_check = (now - last_check_at) >= HEALTH_INTERVAL

            if not in_grace and due_for_check:
                last_check_at = now
                if health_check():
                    health_failures = 0
                    last_healthy_at = now
                    ensure_im_channels()
                else:
                    health_failures += 1
                    log.warning("健康检查失败 (%d/%d)", health_failures, HEALTH_MAX_FAILURES)
                    if health_failures >= HEALTH_MAX_FAILURES:
                        log.error("连续 %d 次健康检查失败, 判定假死, 强制重启", HEALTH_MAX_FAILURES)
                        stop_process(server_proc.pid, "假死服务器")
                        remove_pid(CHILD_PID_FILE)
                        break

            time.sleep(1)  # 1 秒轮询, 不再 30 秒睡死

        if not running:
            break

        # 重启逻辑
        now = time.monotonic()
        if (now - last_healthy_at) > RESTART_WINDOW:
            # 长时间稳定运行过, 重置计数器
            restart_count = 0

        restart_count += 1
        if restart_count > MAX_RESTARTS:
            log.critical("达到最大重启次数 (%d), 守护器退出", MAX_RESTARTS)
            sys.exit(1)

        backoff = min(RESTART_BACKOFF_BASE ** restart_count, RESTART_BACKOFF_MAX)
        log.info("第 %d 次重启, %ds 后重试...", restart_count, backoff)
        # 可中断的等待
        wait_end = time.monotonic() + backoff
        while running and time.monotonic() < wait_end:
            time.sleep(0.5)

    # 清理
    if server_proc and server_proc.poll() is None:
        stop_process(server_proc.pid, "服务器")
    remove_pid(CHILD_PID_FILE)
    remove_pid(PID_FILE)
    log.info("守护器已退出")


# ── 子命令 ──

_lock_fd = None

def cmd_start(daemon: bool = False) -> None:
    """启动守护器."""
    global _lock_fd
    import fcntl
    
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    _lock_fd = open(str(PID_FILE) + ".lock", "w")
    try:
        fcntl.flock(_lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, IOError):
        print("✗ 守护器已在运行 (锁定文件被占用), 请先 stop")
        sys.exit(1)

    existing = read_pid(PID_FILE)
    if existing and is_alive(existing):
        print(f"✗ 守护器已在运行 (PID {existing}), 请先 stop")
        sys.exit(1)

    if daemon:
        # Fork 到后台
        pid = os.fork()
        if pid > 0:
            # 父进程
            time.sleep(0.5)
            if is_alive(pid):
                print(f"✓ 守护器已启动 (PID {pid})")
                print(f"  日志: {LOG_FILE}")
                print(f"  停止: python cortexd.py stop")
            else:
                print(f"✗ 守护器启动失败")
            sys.exit(0)
        # 子进程: 脱离终端
        os.setsid()
        # 关闭标准 I/O
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 0)
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        os.close(devnull)

    write_pid(PID_FILE, os.getpid())
    atexit.register(lambda: remove_pid(PID_FILE))

    log.info("═" * 50)
    log.info("Cortex 守护器启动 (PID %d, port %d)", os.getpid(), PORT)
    log.info("═" * 50)

    watchdog_loop()


def cmd_stop() -> None:
    """停止守护器 + 服务器."""
    # 先停服务器
    child_pid = read_pid(CHILD_PID_FILE)
    if child_pid and is_alive(child_pid):
        print(f"⏳ 停止服务器 (PID {child_pid})...")
        stop_process(child_pid, "服务器")
        remove_pid(CHILD_PID_FILE)

    # 再停守护器
    daemon_pid = read_pid(PID_FILE)
    if daemon_pid and is_alive(daemon_pid):
        print(f"⏳ 停止守护器 (PID {daemon_pid})...")
        stop_process(daemon_pid, "守护器")
        remove_pid(PID_FILE)
        print("✓ 已停止")
    else:
        remove_pid(PID_FILE)
        if not child_pid or not is_alive(child_pid):
            print("ℹ 没有运行中的进程")
        else:
            print("✓ 服务器已停止")


def cmd_restart(daemon: bool = False) -> None:
    cmd_stop()
    time.sleep(1)
    cmd_start(daemon=daemon)


def cmd_status() -> None:
    """打印进程状态."""
    daemon_pid = read_pid(PID_FILE)
    child_pid = read_pid(CHILD_PID_FILE)

    daemon_alive = daemon_pid and is_alive(daemon_pid)
    child_alive = child_pid and is_alive(child_pid)

    print("┌─────────────────────────────────┐")
    print("│   Mimosa 进程状态                │")
    print("├─────────────────────────────────┤")

    if daemon_alive:
        print(f"│  守护器:  ✅ 运行中 (PID {daemon_pid:<6})|")
    else:
        print(f"│  守护器:  ❌ 未运行              |")

    if child_alive:
        print(f"│  服务器:  ✅ 运行中 (PID {child_pid:<6})|")
        # 健康检查
        healthy = health_check()
        status = "✅ 健康" if healthy else "⚠️  无响应"
        print(f"│  健康:    {status:<23}|")
    else:
        print(f"│  服务器:  ❌ 未运行              |")

    print(f"│  端口:    {PORT:<23}|")
    print(f"│  日志:    logs/cortexd.log       |")
    print("└─────────────────────────────────┘")

    sys.exit(0 if child_alive else 1)


# ── Main ──

def main():
    parser = argparse.ArgumentParser(
        description="Mimosa 进程守护器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python cortexd.py start           # 前台启动 (Ctrl+C 停止)
  python cortexd.py start --daemon  # 后台守护模式
  python cortexd.py stop            # 优雅停机
  python cortexd.py restart         # 重启
  python cortexd.py status          # 查看状态
        """,
    )
    sub = parser.add_subparsers(dest="command", help="子命令")

    p_start = sub.add_parser("start", help="启动服务")
    p_start.add_argument("--daemon", "-d", action="store_true", help="后台守护模式")

    sub.add_parser("stop", help="停止服务")

    p_restart = sub.add_parser("restart", help="重启服务")
    p_restart.add_argument("--daemon", "-d", action="store_true", help="后台守护模式")

    sub.add_parser("status", help="查看状态")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "start":
        cmd_start(daemon=args.daemon)
    elif args.command == "stop":
        cmd_stop()
    elif args.command == "restart":
        cmd_restart(daemon=args.daemon)
    elif args.command == "status":
        cmd_status()


if __name__ == "__main__":
    main()
