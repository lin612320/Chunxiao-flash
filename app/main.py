"""统一入口：优先桌面端，缺少 PySide6 时自动降级 CLI。"""
from __future__ import annotations

import sys


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] in ("patrol", "diagnose", "tools", "call", "daemon", "service", "status", "api", "chat", "model"):
        from .cli import main as cli_main
        return cli_main()
    try:
        import PySide6  # noqa: F401
    except ImportError:
        print("未检测到 PySide6，已切换到命令行模式。使用 --help 查看命令。", file=sys.stderr)
        from .cli import main as cli_main
        sys.argv = [sys.argv[0], "patrol"] if len(sys.argv) == 1 else sys.argv
        return cli_main()
    from .desktop import main as desktop_main
    return desktop_main()


if __name__ == "__main__":
    raise SystemExit(main())
