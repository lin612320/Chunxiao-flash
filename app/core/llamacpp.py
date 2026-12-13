"""本地模型运行时管理（llama.cpp `llama-server`）。

职责：
  - 定位二进制与 GGUF 模型文件
  - 启动 / 停止常驻的 llama-server（CPU 推理，OpenAI 兼容 /v1）
  - 健康检查，供 CLI / 桌面端 / MCP 调用前自动确保模型就绪

设计取舍：不用 Ollama 的调度器。Ollama 在 Intel 核显机器上拉起 llama-server
子进程会以 exit status 5 立刻失败（手动执行同样参数却正常），因此改为由本模块
直接托管一个长驻进程，模型常驻内存，稳定性与响应速度都更好。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from .config import ROOT, get_config
from .logger import get_logger

log = get_logger()

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _resolve(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (ROOT / p)


class LlamaRunner:
    """管理一个常驻的 llama-server 进程。"""

    def __init__(self, cfg: Optional[Dict[str, Any]] = None) -> None:
        self.cfg = cfg or get_config()
        self.binary = _resolve(str(self.cfg.get("model.llamacpp_binary", "bin/llama-server.exe")))
        self.model_path = _resolve(str(self.cfg.get("model.llamacpp_model", "models/chunxiao-main.gguf")))
        self.port = int(self.cfg.get("model.llamacpp_port", 8721))
        self.host = f"http://127.0.0.1:{self.port}"
        self.ctx = int(self.cfg.get("model.num_ctx", 4096))
        self.threads = int(self.cfg.get("model.threads", 0)) or max(4, (os.cpu_count() or 8) - 4)
        self.log_path = ROOT / "logs" / "llama-server.log"

    # ------------------------------------------------------------ 状态
    def is_running(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.host}/health", timeout=2) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def info(self) -> Dict[str, Any]:
        return {
            "running": self.is_running(),
            "binary": str(self.binary),
            "binary_exists": self.binary.exists(),
            "model": str(self.model_path),
            "model_exists": self.model_path.exists(),
            "host": self.host,
            "ctx": self.ctx,
            "threads": self.threads,
        }

    # ------------------------------------------------------------ 命令装配
    def command(self) -> list:
        return [
            str(self.binary),
            "--model", str(self.model_path),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-c", str(self.ctx),
            "-np", "1",
            "-t", str(self.threads),
            "-ngl", "0",
            "-b", "512",
            "-ub", "512",
            "--jinja",
            "--no-webui",
            "--log-verbosity", "2",
        ]

    # ------------------------------------------------------------ 启停
    def start(self, wait_seconds: int = 90) -> bool:
        if self.is_running():
            return True
        if not self.binary.exists():
            log.error("llamacpp.binary_missing", path=str(self.binary))
            return False
        if not self.model_path.exists():
            log.error("llamacpp.model_missing", path=str(self.model_path))
            return False

        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = self.command()
        log.info("llamacpp.start", port=self.port, model=self.model_path.name)
        try:
            with open(self.log_path, "ab") as fh:
                proc = subprocess.Popen(
                    cmd,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    cwd=str(ROOT),
                    creationflags=CREATE_NO_WINDOW,
                )
        except OSError as exc:
            log.error("llamacpp.start_failed", error=str(exc))
            return False

        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if self.is_running():
                log.info("llamacpp.ready", port=self.port, pid=proc.pid)
                return True
            if proc.poll() is not None:
                log.error("llamacpp.exited", code=proc.returncode, log=str(self.log_path))
                return False
            time.sleep(0.7)
        log.warn("llamacpp.timeout", seconds=wait_seconds)
        return False

    def stop(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            script = (
                "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | "
                "Where-Object { $_.CommandLine -like '*{port}*' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
            ).format(port=self.port)
            subprocess.run(["powershell", "-NoProfile", "-Command", script],
                           capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            log.error("llamacpp.stop_failed", error=str(exc))
            return False

    def ensure(self, wait_seconds: int = 90) -> bool:
        """确保模型可用（已在跑就复用）。"""
        return self.start(wait_seconds=wait_seconds)


def main(argv: Optional[list] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Chunxiao-flash 本地模型运行时")
    parser.add_argument("action", nargs="?", default="start",
                        choices=["start", "stop", "restart", "status"])
    parser.add_argument("--wait", type=int, default=90)
    args = parser.parse_args(argv)

    runner = LlamaRunner()
    if args.action == "start":
        ok = runner.start(wait_seconds=args.wait)
    elif args.action == "stop":
        ok = runner.stop()
    elif args.action == "restart":
        runner.stop()
        time.sleep(1.5)
        ok = runner.start(wait_seconds=args.wait)
    else:
        print(json.dumps(runner.info(), ensure_ascii=False, indent=2))
        return 0

    info = runner.info()
    status = "就绪" if info["running"] else "未就绪"
    print(f"[{status}] {info['host']}  模型={Path(info['model']).name}  上下文={info['ctx']}")
    if not info["running"]:
        print(f"日志：{ROOT / 'logs' / 'llama-server.log'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
