"""OpenAI 兼容 API 服务器：让 qoder / dsh / WorkBuddy 等 harness 直接接入。

实现标准端点：
  GET  /v1/models                      列出可用模型
  POST /v1/chat/completions            对话（流式/非流式，支持 tools）
  POST /v1/chunxiao/patrol             主动触发一次系统巡检
  GET  /v1/chunxiao/tools              列出工具
  GET  /health                         健康检查

设计：
  - 基于标准库 http.server，零第三方依赖，断网可用
  - 把 Agent 的工具调用轨迹序列化成 markdown 文本嵌入回复，
    这样任何只认 OpenAI 格式的 harness 都能看到「⚙ 工具调用」符号
"""
from __future__ import annotations

import argparse
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from ..core.agent import Agent
from ..core.config import get_config
from ..core.engine import Engine
from ..core.logger import get_logger
from ..core.tools import list_tools

log = get_logger()

MODEL_IDS = ["chunxiao-flash", "chunxiao-flash-fast"]


def _trace_to_markdown(trace: List[Dict[str, Any]]) -> str:
    """把工具调用轨迹转成带符号的 markdown，嵌入回复正文。"""
    lines: List[str] = []
    for event in trace:
        sym = event.get("symbol", "")
        kind = event.get("kind", "")
        text = event.get("text", "")
        if kind == "thought":
            lines.append(f"> {sym} 思考：{text}")
        elif kind == "tool":
            lines.append(f"⚙ `{text}`")
        elif kind == "result":
            lines.append(f"   {sym} {text}")
        elif kind == "confirm":
            lines.append(f"⚠ {text}")
        # answer 不重复输出，正文即答案
    return "\n".join(lines)


def _agent_reply_to_content(reply: Any, show_trace: bool = True) -> str:
    content = reply.text or ""
    if show_trace and reply.trace:
        trace_md = _trace_to_markdown([t.to_dict() for t in reply.trace])
        if trace_md:
            content = f"{trace_md}\n\n---\n\n{content}"
    return content


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    agents: Dict[str, Agent] = {}
    _lock = threading.Lock()

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("http.request", method=self.command, path=self.path, client=self.client_address[0])

    # ---------- 响应工具 ----------
    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_sse(self, chunks: List[Dict[str, Any]], final: Dict[str, Any]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        for obj in chunks:
            line = f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
            try:
                self.wfile.write(line.encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
        self.wfile.write(f"data: {json.dumps(final, ensure_ascii=False)}\n\n".encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _read_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}

    def _get_agent(self, key: str, model: str = "") -> Agent:
        with self._lock:
            if key not in self.agents:
                fast = "fast" in model
                model_name = get_config().get("model.fast") if fast else None
                self.agents[key] = Agent(model_name)
            return self.agents[key]

    # ---------- 路由 ----------
    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            self._send_json(200, {"status": "ok", "service": "chunxiao-flash"})
        elif path == "/v1/models":
            self._send_json(200, {
                "object": "list",
                "data": [
                    {"id": m, "object": "model", "created": int(time.time()), "owned_by": "local"}
                    for m in MODEL_IDS
                ],
            })
        elif path == "/v1/chunxiao/tools":
            self._send_json(200, {"tools": list_tools()})
        else:
            self._send_json(404, {"error": {"message": "Not found", "type": "invalid_request_error"}})

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/v1/chat/completions":
            self._chat_completions()
        elif path == "/v1/chunxiao/patrol":
            body = self._read_body()
            report = Engine().patrol(auto=body.get("auto", True))
            self._send_json(200, report.to_dict())
        else:
            self._send_json(404, {"error": {"message": "Not found", "type": "invalid_request_error"}})

    def _chat_completions(self) -> None:
        body = self._read_body()
        messages: List[Dict[str, Any]] = body.get("messages", [])
        if not messages:
            self._send_json(400, {"error": {"message": "messages is required", "type": "invalid_request_error"}})
            return

        model = str(body.get("model", "chunxiao-flash"))
        stream = bool(body.get("stream", False))
        session = str(body.get("user") or self.headers.get("X-Session-Id") or "default")
        agent = self._get_agent(session, model)

        # 支持 OpenAI tools 参数：若 harness 传入自己的工具定义，
        # 当前版本忽略（Agent 用内置工具），但保留字段兼容
        _ = body.get("tools")

        # 取最后一条用户消息
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                content = m.get("content", "")
                if isinstance(content, list):
                    user_text = " ".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                else:
                    user_text = str(content)
                break
        if not user_text:
            user_text = "请帮我检查一下电脑状态"

        reply = agent.chat(user_text)
        content = _agent_reply_to_content(reply)
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        if stream:
            chunks: List[Dict[str, Any]] = []
            # 分段推送，模拟流式效果
            step = 24
            for i in range(0, len(content), step):
                piece = content[i:i + step]
                chunks.append({
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "delta": {"content": piece},
                        "finish_reason": None,
                    }],
                })
            final = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            self._send_sse(chunks, final)
        else:
            self._send_json(200, {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }],
                "usage": {
                    "prompt_tokens": len(user_text),
                    "completion_tokens": len(content),
                    "total_tokens": len(user_text) + len(content),
                },
            })


def run(host: str = "127.0.0.1", port: int = 8000) -> int:
    server = ThreadingHTTPServer((host, port), Handler)
    log.audit("api.server_start", host=host, port=port)
    print(f"Chunxiao-flash API running at http://{host}:{port}")
    print(f"OpenAI-compatible endpoint: http://{host}:{port}/v1")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main() -> int:
    cfg = get_config()
    parser = argparse.ArgumentParser(description="Chunxiao-flash OpenAI-compatible API server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    return run(args.host, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
