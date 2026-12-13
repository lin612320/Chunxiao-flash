"""无人值守守护：定时巡检 + Windows 计划任务自启动注册。"""
from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from .config import ROOT, get_config
from .engine import Engine
from .logger import get_logger

log = get_logger()
_STOP = False


def _handle_stop(signum, frame) -> None:
    global _STOP
    _STOP = True


def run() -> int:
    """前台运行守护循环（由计划任务或 start-daemon.bat 拉起，可隐藏窗口）。"""
    global _STOP
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    cfg = get_config()
    engine = Engine()
    interval = cfg.get("daemon.interval_seconds", 300)
    delay = cfg.get("daemon.startup_delay_seconds", 30)
    log.audit("daemon.start", interval=interval, delay=delay)

    if delay > 0:
        time.sleep(delay)

    while not _STOP:
        started = time.time()
        try:
            report = engine.patrol(auto=True)
            out = ROOT / "logs" / "patrol-latest.json"
            out.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:
            log.error("daemon.patrol_failed", error=str(exc))
        elapsed = time.time() - started
        wait = max(1, interval - elapsed)
        end = time.time() + wait
        while not _STOP and time.time() < end:
            time.sleep(min(1, end - time.time()))
    log.audit("daemon.stop")
    return 0


def install_task() -> bool:
    """注册开机自启计划任务（最高权限运行时才成功）。"""
    bat = ROOT / "scripts" / "start-daemon.bat"
    cmd = [
        "schtasks", "/Create", "/TN", "ChunxiaoFlashDaemon",
        "/TR", f'"{bat}"', "/SC", "ONSTART", "/RL", "HIGHEST", "/F",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        ok = proc.returncode == 0
        log.audit("daemon.install_task", ok=ok)
        return ok
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.error("daemon.install_task_failed", error=str(exc))
        return False


def uninstall_task() -> bool:
    try:
        proc = subprocess.run(
            ["schtasks", "/Delete", "/TN", "ChunxiaoFlashDaemon", "/F"],
            capture_output=True, timeout=30,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def task_status() -> str:
    try:
        proc = subprocess.run(
            ["schtasks", "/Query", "/TN", "ChunxiaoFlashDaemon"],
            capture_output=True, timeout=20,
        )
        text = proc.stdout.decode("utf-8", errors="replace")
        for line in text.splitlines():
            if "状态" in line or "Status" in line:
                return line.strip()
        return "已注册" if proc.returncode == 0 else "未注册"
    except (OSError, subprocess.TimeoutExpired):
        return "未注册"
