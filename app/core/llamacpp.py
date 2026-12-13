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
import socket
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

# 端口不能写死：进程被杀后旧端口会留一堆 TIME_WAIT，直接重绑会 bind 失败
# （llama-server 表现为 exit code 5 且没有任何日志）。所以启动时挑一个真正空闲的
# 端口，把结果写进 runtime/model.port，所有内部客户端都读这个文件。
PORT_FILE = ROOT / "runtime" / "model.port"


def _resolve(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (ROOT / p)


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def choose_port(preferred: int) -> int:
    """优先用配置端口；被占住就换一个。"""
    if _port_free(preferred):
        return preferred
    return _ephemeral_port()


def _ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))          # 让内核分配
        return int(sock.getsockname()[1])


def active_port() -> int:
    """当前实际在用的模型端口（写死在配置文件里的只是首选值）。"""
    try:
        return int(PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return int(get_config().get("model.llamacpp_port", 8721))


def active_host() -> str:
    return f"http://127.0.0.1:{active_port()}"


def clean_env() -> Dict[str, str]:
    """Windows 环境块里常同时存在 HTTPS_PROXY 与 https_proxy。

    PowerShell 用大小写不敏感的字典装环境变量，遇到这种重复键直接抛
    「已添加了具有相同键的项」，Start-Process 根本执行不了。这里丢掉小写重复项。
    """
    env: Dict[str, str] = {}
    existing = {k.upper() for k in os.environ}
    for key, value in os.environ.items():
        if key.islower() and key.upper() in existing:
            continue
        env[key] = value
    return env


class LlamaRunner:
    """管理一个常驻的 llama-server 进程。"""

    def __init__(self, cfg: Optional[Dict[str, Any]] = None) -> None:
        self.cfg = cfg or get_config()
        self.binary = _resolve(str(self.cfg.get("model.llamacpp_binary", "bin/llama-server.exe")))
        self.model_path = _resolve(str(self.cfg.get("model.llamacpp_model", "models/chunxiao-main.gguf")))
        self.preferred_port = int(self.cfg.get("model.llamacpp_port", 8721))
        self.port = active_port()
        self.host = f"http://127.0.0.1:{self.port}"
        self.ctx = int(self.cfg.get("model.num_ctx", 4096))
        self.threads = int(self.cfg.get("model.threads", 0)) or max(4, (os.cpu_count() or 8) - 4)
        self.log_path = ROOT / "logs" / "llama-server.log"

    # ------------------------------------------------------------ 状态
    def is_running(self) -> bool:
        seen = set()
        for port in (self.port, active_port(), self.preferred_port):
            if port in seen:
                continue
            seen.add(port)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
                    if resp.status == 200:
                        self.port = port
                        self.host = f"http://127.0.0.1:{port}"
                        return True
            except (urllib.error.URLError, OSError):
                continue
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
        plans = [choose_port(self.preferred_port)]
        spare = _ephemeral_port()
        if spare not in plans:
            plans.append(spare)   # 首选端口刚死过（TIME_WAIT）时，换个端口再来一次

        for index, port in enumerate(plans):
            timeout = wait_seconds if index == 0 else min(wait_seconds, 30)
            if self._launch(port, timeout):
                return True
        return False

    def _launch(self, port: int, wait_seconds: int) -> bool:
        self.port = port
        self.host = f"http://127.0.0.1:{port}"
        cmd = self.command()
        log.info("llamacpp.start", port=port, model=self.model_path.name)

        # 记下当前日志长度，失败时只回读这次尝试新写的内容
        try:
            offset = self.log_path.stat().st_size
        except OSError:
            offset = 0

        proc = self._spawn(cmd)
        if proc is None:
            return False

        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if self.is_running():
                PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
                PORT_FILE.write_text(str(self.port), encoding="utf-8")
                log.info("llamacpp.ready", port=self.port, pid=proc.pid)
                return True
            if proc.poll() is not None:
                # 子进程自己退了：立刻失败，不留用户干等
                tail = self._read_tail(offset, 400)
                log.error("llamacpp.exited", code=proc.returncode,
                          port=self.port, tail=tail)
                return False
            time.sleep(0.7)
        log.warn("llamacpp.timeout", seconds=wait_seconds, port=self.port)
        try:
            proc.kill()
        except OSError:
            pass
        return False

    def _read_tail(self, offset: int, limit: int) -> str:
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(offset)
                return fh.read()[-limit:].decode("utf-8", "replace")
        except OSError:
            return ""

    def _spawn(self, cmd: list):
        """以干净环境启动 llama-server，输出并入 logs/llama-server.log。"""
        flags = CREATE_NO_WINDOW
        try:
            with open(self.log_path, "ab") as fh:
                return subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    cwd=str(ROOT),
                    env=clean_env(),
                    creationflags=flags,
                )
        except OSError as exc:
            log.error("llamacpp.start_failed", error=str(exc))
            return None

    def stop(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            script = (
                "Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\" | "
                "Where-Object { $_.CommandLine -like '*chunxiao-main.gguf*' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", script],
                           capture_output=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW, env=clean_env())
            try:
                PORT_FILE.unlink()
            except OSError:
                pass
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
