"""结构化日志：控制台 + 文件双输出，无人值守时静默写文件。"""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from .config import ROOT, get_config

_LEVELS = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40, "AUDIT": 50}


class Logger:
    def __init__(self, name: str = "chunxiao") -> None:
        self.name = name
        self.lock = threading.Lock()
        self.log_dir = ROOT / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.file = self.log_dir / f"chunxiao-{datetime.now():%Y%m%d}.log"
        self.min_level = _LEVELS["DEBUG"]

    def _emit(self, severity: str, message: str, **fields: Any) -> None:
        if _LEVELS[severity] < self.min_level:
            return
        record: Dict[str, Any] = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "level": severity,
            "logger": self.name,
            "message": message,
        }
        if fields:
            record["fields"] = fields
        line = json.dumps(record, ensure_ascii=False)
        with self.lock:
            try:
                with self.file.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass
            if severity in ("WARN", "ERROR", "AUDIT"):
                print(f"[{severity}] {message}", file=sys.stderr, flush=True)

    def debug(self, msg: str, **kw: Any) -> None:
        self._emit("DEBUG", msg, **kw)

    def info(self, msg: str, **kw: Any) -> None:
        self._emit("INFO", msg, **kw)

    def warn(self, msg: str, **kw: Any) -> None:
        self._emit("WARN", msg, **kw)

    def error(self, msg: str, **kw: Any) -> None:
        self._emit("ERROR", msg, **kw)

    def audit(self, msg: str, **kw: Any) -> None:
        """审计日志：所有修复动作、授权判断、执行结果都走这里。"""
        self._emit("AUDIT", msg, **kw)


_log: Logger | None = None


def get_logger() -> Logger:
    global _log
    if _log is None:
        _log = Logger()
    return _log
