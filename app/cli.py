"""命令行入口：无人值守守护 / 手动巡检 / 症状诊断 / 工具直调。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import daemon, llm, rag, tools
from .core.config import ROOT, get_config
from .core.engine import Engine


def cmd_patrol(args: argparse.Namespace) -> int:
    engine = Engine()
    report = engine.patrol(auto=not args.no_fix)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


def cmd_diagnose(args: argparse.Namespace) -> int:
    engine = Engine()
    report = engine.fix_symptom(" ".join(args.symptom), auto=args.yes)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    for t in tools.list_tools():
        print(f"[{t['level']:4}] {t['id']:22} {t['name']:12} - {t['description']}")
    return 0


def cmd_call(args: argparse.Namespace) -> int:
    tool = tools.get_tool(args.tool)
    if tool is None:
        print(f"未知工具: {args.tool}", file=sys.stderr)
        return 2
    if tool.level not in ("READ", "L1") and not args.yes:
        print(f"工具 {tool.id} 属于 {tool.level} 风险，需加 --yes 确认", file=sys.stderr)
        return 3
    params = {}
    for item in args.param:
        if "=" in item:
            k, v = item.split("=", 1)
            params[k] = v
    res = tool.invoke(params, auto=args.yes)
    print(json.dumps({"summary": res.summary, "detail": res.detail, "verify": res.verify}, ensure_ascii=False, indent=2))
    return 0 if res.ok else 1


def cmd_daemon(args: argparse.Namespace) -> int:
    return daemon.run()


def cmd_service(args: argparse.Namespace) -> int:
    if args.action == "install":
        ok = daemon.install_task()
        print("计划任务注册成功（开机自启）" if ok else "注册失败，请以管理员身份运行")
        return 0 if ok else 1
    if args.action == "uninstall":
        ok = daemon.uninstall_task()
        print("已取消开机自启" if ok else "取消失败")
        return 0 if ok else 1
    print(f"守护任务状态: {daemon.task_status()}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    client = llm.create_client()
    models = client.list_models()
    hits = rag.retrieve("网络 无法上网 DNS 故障")
    print(json.dumps({
        "root": str(ROOT),
        "model_available": client.available(),
        "models": models,
        "kb_chunks": len(rag.get_index().chunks),
        "rag_sample": [h["source"] for h in hits],
        "daemon_task": daemon.task_status(),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_api(args: argparse.Namespace) -> int:
    from .api.server import run as api_run
    return api_run(args.host, args.port)


def cmd_model(args: argparse.Namespace) -> int:
    """本地模型运行时：start / stop / restart / status。"""
    from .core import llamacpp
    return llamacpp.main([args.action, "--wait", str(args.wait)])


def cmd_chat(args: argparse.Namespace) -> int:
    """命令行对话模式，展示工具调用符号轨迹。"""
    from .core.agent import Agent
    agent = Agent()
    print("Chunxiao-flash Agent 对话模式。输入 exit 退出。\n")
    while True:
        try:
            text = input("你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in ("exit", "quit", "bye"):
            break
        if not text:
            continue
        reply = agent.chat(text)
        for ev in reply.trace:
            if ev.kind == "tool":
                print(f"  {ev.symbol} {ev.text}")
            elif ev.kind == "result":
                print(f"     {ev.symbol} {ev.text}")
            elif ev.kind == "confirm":
                print(f"  {ev.symbol} {ev.text}")
        print(f"\nChunxiao: {reply.text}\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="chunxiao-flash",
        description="Chunxiao-flash 本地离线电脑自检修复系统",
    )
    sub = p.add_subparsers(dest="command", required=True)

    pp = sub.add_parser("patrol", help="执行一次巡检（默认自动修复 L1）")
    pp.add_argument("--no-fix", action="store_true", help="只巡检不修复")
    pp.set_defaults(func=cmd_patrol)

    pd = sub.add_parser("diagnose", help="诊断描述的症状")
    pd.add_argument("symptom", nargs="+", help="症状描述")
    pd.add_argument("--yes", action="store_true", help="自动确认执行建议工具")
    pd.set_defaults(func=cmd_diagnose)

    sub.add_parser("tools", help="列出所有可用工具").set_defaults(func=cmd_tools)

    pc = sub.add_parser("call", help="直接调用一个工具")
    pc.add_argument("tool", help="工具 ID")
    pc.add_argument("--param", action="append", default=[], help="参数 key=value，可多次")
    pc.add_argument("--yes", action="store_true", help="确认执行（L2 及以上必需）")
    pc.set_defaults(func=cmd_call)

    sub.add_parser("daemon", help="前台运行无人值守守护循环").set_defaults(func=cmd_daemon)

    ps = sub.add_parser("service", help="管理开机自启计划任务")
    ps.add_argument("action", nargs="?", choices=["status", "install", "uninstall"], default="status")
    ps.set_defaults(func=cmd_service)

    sub.add_parser("status", help="查看系统整体状态").set_defaults(func=cmd_status)

    pa = sub.add_parser("api", help="启动 OpenAI 兼容 API 服务器")
    pa.add_argument("--host", default="127.0.0.1")
    pa.add_argument("--port", type=int, default=8000)
    pa.set_defaults(func=cmd_api)

    sub.add_parser("chat", help="进入命令行对话模式").set_defaults(func=cmd_chat)

    pm = sub.add_parser("model", help="本地模型运行时（llama.cpp）")
    pm.add_argument("action", nargs="?", default="status",
                    choices=["start", "stop", "restart", "status"])
    pm.add_argument("--wait", type=int, default=120)
    pm.set_defaults(func=cmd_model)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
