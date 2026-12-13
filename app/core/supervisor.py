"""模型守护进程（独立于 API 进程）。

为什么需要它：API 进程内直接拉起 llama-server 在这台机器上会以 exit code 5
立刻退出（同样的命令在普通 Python 进程里 4 秒就能就绪）。所以把「保证模型活着」
这件事交给一个独立进程，API 只负责快速失败 + 降级到规则引擎。

用法：
    python -m app.core.supervisor            # 前台守护
    python -m app.core.supervisor --once     # 只检查一次
"""
from __future__ import annotations

import argparse
import time

from .llamacpp import LlamaRunner, active_port
from .logger import get_logger

log = get_logger()


def tick(runner: LlamaRunner, wait_seconds: int) -> bool:
    if runner.is_running():
        return True
    log.warn("supervisor.model_down", port=active_port())
    ok = runner.start(wait_seconds=wait_seconds)
    log.info("supervisor.restarted" if ok else "supervisor.restart_failed",
             port=runner.port)
    return ok


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chunxiao-flash 模型守护进程")
    parser.add_argument("--interval", type=int, default=10, help="巡检间隔（秒）")
    parser.add_argument("--wait", type=int, default=60, help="拉起时最长等待（秒）")
    parser.add_argument("--once", action="store_true", help="只检查一次就退出")
    args = parser.parse_args(argv)

    runner = LlamaRunner()
    log.audit("supervisor.start", interval=args.interval)

    if args.once:
        return 0 if tick(runner, args.wait) else 1

    failures = 0
    while True:
        try:
            if tick(runner, args.wait):
                failures = 0
            else:
                failures += 1
                # 连续失败就退避，避免 CPU 被打满
                time.sleep(min(300, args.interval * (2 ** min(failures, 4))))
        except KeyboardInterrupt:
            log.audit("supervisor.stop", reason="interrupt")
            return 0
        except Exception as exc:  # noqa: BLE001 - 守护进程不能因为一次异常退出
            log.error("supervisor.error", error=f"{type(exc).__name__}: {exc}")
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
