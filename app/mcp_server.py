"""Chunxiao-flash MCP 服务（stdio）。

把本地诊断 / 修复能力以 MCP 工具形式暴露给 WorkBuddy、Claude Desktop、
Cursor 等支持 MCP 的客户端。走 stdio + 换行分隔的 JSON-RPC 2.0，零第三方依赖。

启动方式（由客户端自动拉起）：
    D:\\Chunxiao-flash\\runtime\\Scripts\\python.exe -m app.mcp_server

注意：stdout 是协议通道，任何 print 都会破坏协议，因此启动时把 fd 1
重定向到 stderr，协议数据通过事先复制的 fd 写出。
"""
from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------- 协议通道保护
# 先复制真实 stdout 的 fd，再把 fd 1 指向 stderr，之后所有 print/日志都落到 stderr
_CHANNEL = None
try:
    _CHANNEL = os.fdopen(os.dup(1), "wb", 0)
    os.dup2(2, 1)
except Exception:  # pragma: no cover - 极端环境下退化为直接用 sys.stdout
    _CHANNEL = None
sys.stdout = sys.stderr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SERVER_NAME = "chunxiao-flash"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL = "2024-11-05"

# ---------------------------------------------------------------------- 工具定义

TOOL_DEFS: List[Dict[str, Any]] = [
    {
        "name": "chunxiao_chat",
        "description": (
            "与 Chunxiao-flash 本地电脑自检修复 Agent 对话。它运行在本机、可离线工作，"
            "会用自然语言回答电脑故障问题，并能自主调用本地诊断工具（查网络/DNS/服务/"
            "磁盘/事件日志/驱动）与低风险修复工具（刷新DNS、重启服务、清理临时文件、"
            "续租IP）。返回内容包含符号化的工具调用轨迹：⚙ 调用、✓ 成功、✗ 失败、◉ 思考。"
            "适用于：电脑出问题、断网、蓝屏、驱动异常、服务停止等需要在本机排查的场景。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": "用户对电脑问题的自然语言描述，例如「电脑连不上网」「DNS 解析失败怎么办」",
                }
            },
            "required": ["message"],
        },
    },
    {
        "name": "chunxiao_patrol",
        "description": (
            "对 Windows 做一次全量系统巡检：采集网络/DNS/网关/服务/磁盘/事件日志/驱动信号，"
            "匹配已知故障规则，并按风险分级处置。返回发现的问题、已执行动作、待确认动作。"
            "这是只读优先的体检工具，建议先用 fix=false 看结论。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "fix": {
                    "type": "boolean",
                    "description": "是否允许自动执行 L1 低风险修复（刷新DNS/重启白名单服务/清理临时文件）。默认 false，只检查不改动系统。",
                }
            },
        },
    },
    {
        "name": "chunxiao_run_tool",
        "description": (
            "直接执行 Chunxiao-flash 注册表中的单个工具，用于精确排查。"
            "先用 chunxiao_status 或 chunxiao_patrol 确认要查什么。"
            "READ 级只读诊断（ipconfig/ping/nslookup/服务状态/磁盘/事件日志/驱动）无需授权；"
            "L1 级修复类工具必须显式传 allow_fix=true 才会执行，L2/L3 一律拒绝。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool_id": {
                    "type": "string",
                    "description": "工具 ID，例如 network_config、ping_gateway、dns_resolve、service_status、disk_space、event_log、driver_status、os_info",
                },
                "params": {
                    "type": "object",
                    "description": "工具参数，例如 {\"target\":\"8.8.8.8\"} 或 {\"service\":\"Dnscache\"}；L1 修复类可用 flush_dns / restart_safe_service / clear_temp_files / release_renew_ip",
                },
                "allow_fix": {
                    "type": "boolean",
                    "description": "是否授权执行 L1 修复类工具，默认 false",
                },
            },
            "required": ["tool_id"],
        },
    },
    {
        "name": "chunxiao_status",
        "description": (
            "查看 Chunxiao-flash 自身运行状态：本地模型是否就绪（Ollama / 3B / 0.5B）、"
            "知识库片段数、可用工具数量与风险分级、守护进程配置。排查模型或环境问题时先看这个。"
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
]

# ---------------------------------------------------------------------- 运行时


class Runtime:
    """延迟加载核心模块，避免 MCP 握手阶段就做重型初始化。"""

    def __init__(self) -> None:
        self._agent = None
        self._engine = None
        self._model_boot_tried = False

    @property
    def agent(self):
        if self._agent is None:
            from app.core.agent import Agent

            self._agent = Agent()
        return self._agent

    @property
    def engine(self):
        if self._engine is None:
            from app.core.engine import Engine

            self._engine = Engine()
        return self._engine

    def ensure_model(self, wait_seconds: int = 60) -> bool:
        """模型没跑起来时尝试自动拉起常驻 llama-server（每个进程只尝试一次）。"""
        from app.core import llm

        client = llm.create_client()
        if client.available():
            return True
        if self._model_boot_tried:
            return False
        self._model_boot_tried = True
        try:
            from app.core.llamacpp import LlamaRunner

            print("[mcp] model not ready, starting llama-server...", file=sys.stderr)
            runner = LlamaRunner()
            ok = runner.start(wait_seconds=wait_seconds)
            print(f"[mcp] llama-server start -> {ok}", file=sys.stderr)
            return ok
        except Exception as exc:  # pragma: no cover
            print(f"[mcp] auto start failed: {exc}", file=sys.stderr)
            return False


RUNTIME = Runtime()


def _render_trace(trace) -> str:
    lines = []
    for ev in trace or []:
        text = (ev.get("text") if isinstance(ev, dict) else getattr(ev, "text", "")) or ""
        sym = (ev.get("symbol") if isinstance(ev, dict) else getattr(ev, "symbol", "")) or ""
        lines.append(f"  {sym} {text}".rstrip())
    return "\n".join(lines)


def _tool_chat(args: Dict[str, Any]) -> str:
    message = (args.get("message") or "").strip()
    if not message:
        raise ValueError("缺少参数 message")
    RUNTIME.ensure_model()
    reply = RUNTIME.agent.chat(message, auto_confirm=False)
    parts = []
    trace = _render_trace(reply.trace)
    if trace:
        parts.append("【工具调用轨迹】\n" + trace)
    parts.append("【回答】\n" + (reply.text or "（无内容）"))
    if reply.pending_confirm:
        pend = "\n".join(f"  ⚠ {p.get('summary') or p.get('tool')}" for p in reply.pending_confirm)
        parts.append("【需要用户确认的高风险操作】\n" + pend)
    parts.append(f"（模型参与：{'是' if reply.model_used else '否，规则引擎独立模式'}）")
    return "\n\n".join(parts)


def _tool_patrol(args: Dict[str, Any]) -> str:
    fix = bool(args.get("fix", False))
    report = RUNTIME.engine.patrol(auto=fix)
    data = report.to_dict()
    lines = [f"巡检时间：{data['timestamp']}", f"模式：{'检查并自动修复 L1' if fix else '只检查（未改动系统）'}"]

    findings = data.get("findings") or []
    if findings:
        lines.append(f"\n发现 {len(findings)} 个问题：")
        for f in findings:
            sev = f.get("severity", "info")
            lines.append(f"  [{sev}] {f.get('title') or f.get('id')} — {f.get('detail', '')}")
    else:
        lines.append("\n未发现已知故障。")

    actions = data.get("actions") or []
    if actions:
        lines.append("\n已执行动作：")
        for a in actions:
            mark = "✓" if a.get("ok") else "✗"
            verify = a.get("verify_ok")
            vs = "" if verify is None else ("（复检通过）" if verify else "（复检未通过）")
            lines.append(f"  {mark} {a.get('summary')} [{a.get('level')}]{vs}")

    pending = data.get("pending") or []
    if pending:
        lines.append("\n待用户确认（未执行）：")
        for p in pending:
            lines.append(f"  ⚠ {p.get('summary') or p.get('tool')} [{p.get('level')}]")

    lines.append(f"\n模型参与：{'是' if data.get('model_used') else '否（规则引擎独立模式）'}")
    return "\n".join(lines)


def _tool_run_tool(args: Dict[str, Any]) -> str:
    from app.core.tools import get_tool

    tool_id = (args.get("tool_id") or "").strip()
    if not tool_id:
        raise ValueError("缺少参数 tool_id")
    tool = get_tool(tool_id)
    if tool is None:
        raise ValueError(f"未知工具：{tool_id}")
    allow_fix = bool(args.get("allow_fix", False))
    if tool.level in ("L2", "L3"):
        raise PermissionError(f"{tool_id} 属于 {tool.level} 风险级，MCP 通道不允许执行，请在桌面端人工确认")
    if tool.level == "L1" and not allow_fix:
        raise PermissionError(f"{tool_id} 为 L1 修复类工具，需显式传 allow_fix=true")
    result = tool.invoke(args.get("params") or {}, auto=allow_fix)
    mark = "✓" if result.ok else "✗"
    body = json.dumps(result.detail, ensure_ascii=False, indent=2, default=str)[:4000]
    return f"{mark} 工具 {tool_id} [{tool.level}] {result.summary}\n{body}"


def _tool_status(args: Dict[str, Any]) -> str:
    from app.core import llm, rag, tools

    client = llm.create_client()
    available = client.available()
    models = client.list_models() if available else []
    tool_list = tools.list_tools()
    levels: Dict[str, int] = {}
    for t in tool_list:
        levels[t["level"]] = levels.get(t["level"], 0) + 1

    try:
        kb_count = len(rag.get_index().chunks)
    except Exception:
        kb_count = -1

    lines = [
        f"MCP 服务：{SERVER_NAME} v{SERVER_VERSION}（stdio）",
        f"本地模型运行时：{'就绪' if available else '未就绪（降级为规则引擎独立模式，首次对话会自动尝试拉起）'}",
        f"后端：{get_config_runtime()}  host={client.host}",
        f"已安装模型：{', '.join(models) if models else '无'}",
        f"知识库片段：{'读取失败' if kb_count < 0 else kb_count}",
        f"可用工具：{len(tool_list)} 个（" + ", ".join(f"{k}×{v}" for k, v in sorted(levels.items())) + "）",
        "风险分级：READ 只读 / L1 低风险可自动 / L2 需确认 / L3 仅出方案",
    ]
    return "\n".join(lines)


def get_config_runtime() -> str:
    from app.core.config import get_config

    return str(get_config().get("model.runtime", "llamacpp"))


HANDLERS = {
    "chunxiao_chat": _tool_chat,
    "chunxiao_patrol": _tool_patrol,
    "chunxiao_run_tool": _tool_run_tool,
    "chunxiao_status": _tool_status,
}

# ---------------------------------------------------------------------- 协议层


def _write(payload: Dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    raw = line.encode("utf-8")
    if _CHANNEL is not None:
        _CHANNEL.write(raw)
        _CHANNEL.flush()
    else:  # pragma: no cover
        sys.__stdout__.write(line)
        sys.__stdout__.flush()


def _result(msg_id: Any, result: Dict[str, Any]) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id: Any, code: int, message: str) -> None:
    _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def _handle(msg: Dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    # 通知类消息无 id，不应回复
    if msg_id is None and method:
        if method == "notifications/initialized":
            return
        if method == "notifications/cancelled":
            return
        return

    if method == "initialize":
        requested = params.get("protocolVersion") or DEFAULT_PROTOCOL
        _result(msg_id, {
            "protocolVersion": requested,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "Chunxiao-flash 是本机离线电脑自检修复 Agent。"
                "常规体检用 chunxiao_patrol(fix=false)；症状咨询用 chunxiao_chat；"
                "精确排查用 chunxiao_run_tool；环境问题先 chunxiao_status。"
                "L1 修复需 allow_fix=true，L2/L3 不会在此通道执行。"
            ),
        })
        return

    if method == "ping":
        _result(msg_id, {})
        return

    if method == "tools/list":
        _result(msg_id, {"tools": TOOL_DEFS})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        handler = HANDLERS.get(name)
        if handler is None:
            _result(msg_id, {
                "content": [{"type": "text", "text": f"未知工具：{name}"}],
                "isError": True,
            })
            return
        try:
            text = handler(arguments)
            _result(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except PermissionError as exc:
            _result(msg_id, {"content": [{"type": "text", "text": f"权限受限：{exc}"}], "isError": True})
        except Exception as exc:
            print(f"[mcp] tool {name} failed: {exc}\n{traceback.format_exc()}", file=sys.stderr)
            _result(msg_id, {"content": [{"type": "text", "text": f"执行失败：{exc}"}], "isError": True})
        return

    if method in ("resources/list", "prompts/list"):
        # 不支持，但返回空集合比报错更兼容
        key = method.split("/")[0]
        _result(msg_id, {key: []})
        return

    _error(msg_id, -32601, f"Method not found: {method}")


def main() -> int:
    stdin = sys.stdin.buffer
    try:
        while True:
            raw = stdin.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                print(f"[mcp] invalid json: {line[:200]}", file=sys.stderr)
                _error(None, -32700, "Parse error")
                continue
            try:
                _handle(msg)
            except Exception as exc:  # pragma: no cover
                print(f"[mcp] handler crash: {exc}\n{traceback.format_exc()}", file=sys.stderr)
                if msg.get("id") is not None:
                    _error(msg.get("id"), -32603, f"Internal error: {exc}")
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
