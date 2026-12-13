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
import re
import threading
import time
import urllib.error
import urllib.request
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

# ---------------------------------------------------------------- 人设与护栏
# harness（qoder / dsh / WorkBuddy）会把整段 agent 系统提示词、历史、压缩摘要
# 一起发过来，长度动辄上万 token。3B 模型在这种「任务上下文」里会失去对话感，
# 表现为复述摘要、续写任务、输出 ## Primary Request and Intent 之类的模板标题。
# 对策是三层：精简上下文 → 在 system 末尾加高优先级回答规则 → 命中模板就重答。
PERSONA = (
    "你是「春晓」(Chunxiao-flash)，一个完全离线运行在用户本机的中文桌面助手，"
    "能检查并修复网络、DNS、服务、磁盘、驱动等电脑问题。"
    "你的说话方式像真人同事：口语、简短、具体，不堆术语，不写报告腔。"
)

ANSWER_RULES = (
    "\n\n【回答规则（优先级最高）】\n"
    "1. 只回答最后一条用户消息。不要复述、总结、续写上面的对话或上下文。\n"
    "2. 禁止输出 '## 标题' 形式的摘要模板（例如 '## Primary Request and Intent'），"
    "不要输出会话总结、任务清单、待办列表。\n"
    "3. 不要替用户假设新任务，不要自问自答，不要扮演第三方。\n"
    "4. 用户只是打招呼或闲聊：用一两句自然中文回应，可顺带说明你能做什么，不要开始诊断。\n"
    "5. 用户描述故障：先用一句话复述症状，再给下一步（能直接做就做，要重启/改注册表先说明风险）。\n"
    "6. 默认中文回答，代码、命令、路径保持原样。"
)

# harness 带 tools 时用这套：强调「动手」而不是「描述」。实测若无脑套用闲聊规则，
# 3B 会返回「我先帮你诊断一下」这种空转文本，tool_calls 变成 null。
TOOL_RULES = (
    "\n\n【工具规则（优先级最高）】\n"
    "1. 需要检查或修复时直接调用工具，不要只用文字说「我这就去查」。\n"
    "2. 信息不足就先调用诊断类工具，不要反复追问用户。\n"
    "3. 只处理最后一条用户消息；不要复述上下文，不要输出 '## 标题' 形式的摘要模板"
    "（如 '## Primary Request and Intent'）。\n"
    "4. 工具返回后用一句自然中文说明结果和下一步。"
)

# 摘要模板特征：命中两条以上视为「跑偏成总结」
_TEMPLATE_MARKERS = (
    "## Primary Request",
    "## Key Technical Concepts",
    "## Files and Code",
    "## Errors and Fixes",
    "## Pending Jobs",
    "## Current Work",
    "## Next Step",
    "## Critical Context",
    "Primary Request and Intent:",
)

# 寒暄 / 身份类短问，走轻量直答路径，不喂 harness 上下文
_SIMPLE_RE = re.compile(
    r"^(你好|您好|hi|hello|hey|嗨|哈喽|哈啰|在吗|在么|在不在|早上好|中午好|下午好|晚上好|晚安|早|"
    r"谢谢|多谢|感谢|谢了|好的|好|ok|okay|嗯+|收到|明白|测试|test|"
    r"你是谁|你叫什么|你是什么模型|你能做什么|你会什么|你有什么用|"
    r"介绍下你自己|介绍一下你自己|介绍下自己|自我介绍一下|怎么用|如何使用|怎么启动)"
    r"[\s!！。.~～,，、?？:：]*$",
    re.I,
)

SYSTEM_CHAR_CAP = 3000      # harness 系统提示词压缩上限（字符）
HISTORY_TOKEN_CAP = 6000    # 历史最多带多少 token，CPU 上再长就慢到不可用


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


def _text_of(content: Any) -> str:
    """把 OpenAI 的 content（字符串或多模态数组）压成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for part in content:
            if isinstance(part, dict):
                if part.get("text"):
                    parts.append(str(part["text"]))
                elif part.get("type") == "image_url":
                    parts.append("[用户发来一张图片]")
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return "" if content is None else str(content)


def _est_tokens(text: str) -> int:
    """保守估算 token 数：中文约 1 token / 1.5 字符。宁多勿少。"""
    return int(len(text) / 1.5) + 1


def _compress_system(block: str) -> str:
    """超长系统提示词做头尾保留式压缩，中间丢弃。"""
    if len(block) <= SYSTEM_CHAR_CAP:
        return block
    head = block[: int(SYSTEM_CHAR_CAP * 0.62)]
    tail = block[-int(SYSTEM_CHAR_CAP * 0.30):]
    return f"{head}\n\n…（此处省略 {len(block) - len(head) - len(tail)} 字 harness 提示词）…\n\n{tail}"


def _last_user_text(messages: List[Dict[str, Any]]) -> str:
    for m in reversed(messages):
        if m.get("role") == "user":
            return _text_of(m.get("content")).strip()
    return ""


def prepare_messages(
    messages: List[Dict[str, Any]],
    ctx: int,
    max_tokens: int,
    has_tools: bool = False,
) -> List[Dict[str, Any]]:
    """把 harness 的请求压成 3B 模型带得动的形状。

    - 多条 system 合并、超长压缩（保留头部身份 + 尾部规则，中间丢弃）
    - 我们自己的人设放最前、回答规则放最后（尾部指令对模型权重最大）
    - 历史从最近往前取，总 token 不超过预算，最后一条用户消息无条件保留
    - has_tools 时换用工具导向的规则，否则 3B 会只说不做
    """
    systems: List[str] = []
    dialog: List[Dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        text = _text_of(m.get("content"))
        if role in ("system", "developer"):
            if text.strip():
                systems.append(text)
        elif role in ("user", "assistant", "tool"):
            item: Dict[str, Any] = {"role": role, "content": text}
            for key in ("name", "tool_call_id", "tool_calls"):
                if m.get(key):
                    item[key] = m[key]
            dialog.append(item)

    harness = _compress_system("\n\n".join(systems))
    rules = TOOL_RULES if has_tools else ANSWER_RULES
    system_text = PERSONA + (f"\n\n{harness}" if harness else "") + rules

    budget = max(600, min(ctx - min(max_tokens, ctx // 2) - 200, HISTORY_TOKEN_CAP))
    used = _est_tokens(system_text)
    kept: List[Dict[str, Any]] = []
    for item in reversed(dialog):
        cost = _est_tokens(item["content"]) + 8
        if used + cost > budget:
            if not kept:  # 最后一条必须留下，超长则截断
                allowed = max(300, int(max(budget - used, 300) * 1.4))
                item["content"] = item["content"][:allowed] + "\n…（内容过长已截断）"
                kept.append(item)
            break
        kept.append(item)
        used += cost
    kept.reverse()
    return [{"role": "system", "content": system_text}] + kept


def simple_chat_messages(body: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """寒暄/身份类短问：丢掉全部 harness 上下文，只带人设直答。

    这是「输入你好却回一堆任务总结」的根治手段——上下文没了，模型无从续写。
    带 tools 的请求不走这条路，避免影响 agent 的工具调用。
    """
    if body.get("tools") or body.get("tool_choice"):
        return None
    text = _last_user_text(body.get("messages") or [])
    if not text or len(text) > 24 or not _SIMPLE_RE.match(text):
        return None
    return [
        {"role": "system", "content": PERSONA + ANSWER_RULES},
        {"role": "user", "content": text},
    ]


def looks_degenerate(text: str) -> bool:
    """回复像「会话摘要/任务报告模板」而不是对话，判定为跑偏。"""
    if not text:
        return False
    hits = sum(1 for marker in _TEMPLATE_MARKERS if marker in text)
    return hits >= 2


_FALLBACK_REPLY = (
    "你好，我是春晓，一个跑在你本机上的离线助手。"
    "想让我看看网络、DNS、服务还是磁盘？直接说症状就行（比如“网页打不开”），我来查。"
)


def _model_call(
    messages: List[Dict[str, Any]],
    max_tokens: int = 256,
    temperature: float = 0.3,
) -> Optional[Dict[str, Any]]:
    """同步调用一次本地模型，失败返回 None（调用方负责兜底）。"""
    cfg = get_config()
    host = cfg.get("model.llamacpp_host", "http://127.0.0.1:8721").rstrip("/")
    payload = {
        "model": "chunxiao-flash",
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    req = urllib.request.Request(
        f"{host}/v1/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("model.timeout_seconds", 180)) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
        log.debug("api.model_call_failed", error=str(exc))
        return None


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
        self.send_header("Connection", "close")
        self.close_connection = True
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

    def _send_stream_agent(
        self,
        agent: "Agent",
        user_text: str,
        model: str,
        completion_id: str,
        created: int,
    ) -> None:
        """流式回复：先发响应头和起始 chunk，Agent 跑完再推正文，其间发心跳保活。

        Agent 是同步阻塞的（内部含多轮工具调用），CPU 上跑一次可能几十秒。
        若等它跑完才发响应头，客户端（dsh / Qoder 等）会在空闲超时后断开重试，
        表现为 "Connection error"。这里先用响应头 + 空 delta 建立流，
        再用 SSE 注释行做心跳，客户端会忽略注释但连接不会空闲。
        """

        def chunk(delta: Dict[str, Any], finish: Any = None) -> Dict[str, Any]:
            return {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        try:
            head = chunk({"role": "assistant", "content": ""})
            self.wfile.write(f"data: {json.dumps(head, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

        box: Dict[str, Any] = {}

        def work() -> None:
            try:
                box["reply"] = agent.chat(user_text)
            except Exception as exc:  # noqa: BLE001 - 错误要回传给客户端
                box["error"] = exc

        worker = threading.Thread(target=work, daemon=True)
        worker.start()

        while worker.is_alive():
            worker.join(timeout=3.0)
            if worker.is_alive():
                try:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return

        reply = box.get("reply")
        if reply is None:
            err = box.get("error")
            content = f"（本地模型处理失败：{err}）" if err else "（本地模型未返回结果）"
        else:
            content = _agent_reply_to_content(reply)

        try:
            step = 24
            for i in range(0, len(content), step):
                piece = chunk({"content": content[i:i + step]})
                self.wfile.write(f"data: {json.dumps(piece, ensure_ascii=False)}\n\n".encode("utf-8"))
                self.wfile.flush()
            self.wfile.write(f"data: {json.dumps(chunk({}, 'stop'), ensure_ascii=False)}\n\n".encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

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

    # ---------- 直通模型 ----------
    _PASS_KEYS = (
        "max_tokens", "max_completion_tokens", "top_p", "top_k", "stop", "seed",
        "presence_penalty", "frequency_penalty", "tools", "tool_choice",
        "parallel_tool_calls", "response_format",
    )

    def _passthrough(self, body: Dict[str, Any], fallback_model: str) -> bool:
        """把请求整形后转给 llama-server，纯代理，不做 Agent 工具循环。

        harness（dsh / Qoder / WorkBuddy）自己管工具：它们把 tools 传进来、
        自己执行 tool_calls。若我们再用内部 Agent 跑一遍工具循环，等于双份
        推理，实测慢 10 倍以上（8.5s → 100s+）。所以默认直通。

        但「直通」不等于「原样转发」：harness 的系统提示词常有一两万 token，
        8K 上下文的 3B 模型会被撑爆（日志里 request exceeds the available
        context size）或干脆复述摘要。所以发送前统一过 prepare_messages。

        llama-server 不可用时返回 False，调用方回退到 Agent（规则引擎降级）。
        """
        cfg = get_config()
        host = cfg.get("model.llamacpp_host", "http://127.0.0.1:8721").rstrip("/")

        max_tokens = body.get("max_tokens") or body.get("max_completion_tokens") \
            or cfg.get("model.max_tokens", 768)
        messages = prepare_messages(
            body.get("messages", []),
            int(cfg.get("model.num_ctx", 8192)),
            int(max_tokens),
            has_tools=bool(body.get("tools")),
        )

        payload: Dict[str, Any] = {
            "model": "chunxiao-flash",
            "messages": messages,
            "temperature": body.get("temperature", cfg.get("model.temperature", 0.2)),
            "stream": bool(body.get("stream", False)),
        }
        for key in self._PASS_KEYS:
            if body.get(key) is not None:
                payload[key] = body[key]
        if "max_completion_tokens" in payload:
            payload["max_tokens"] = payload.pop("max_completion_tokens")
        if payload.get("max_tokens") is None:
            payload["max_tokens"] = max_tokens

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{host}/v1/chat/completions",
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=cfg.get("model.timeout_seconds", 180))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log.debug("api.passthrough_unavailable", error=str(exc))
            return False

        try:
            if payload["stream"]:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.close_connection = True
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                for raw in resp:
                    line = raw.decode("utf-8", "replace")
                    if line.startswith("data:"):
                        line = self._rewrite_sse_line(line)
                    try:
                        self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        return True
                return True

            raw_body = resp.read()
            try:
                obj = json.loads(raw_body)
                obj["model"] = fallback_model
                obj = self._repair_degenerate(obj, body, int(max_tokens))
                self._send_json(200, obj)
            except (json.JSONDecodeError, TypeError):
                self._send_raw(200, raw_body)
            return True
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001 - 关闭失败不该影响响应
                pass

    def _repair_degenerate(
        self,
        obj: Dict[str, Any],
        body: Dict[str, Any],
        max_tokens: int,
    ) -> Dict[str, Any]:
        """回复跑偏成「会话摘要」时，丢掉上下文重答一次。"""
        try:
            content = obj["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError):
            return obj
        if not looks_degenerate(content):
            return obj

        text = _last_user_text(body.get("messages") or [])
        if not text:
            return obj
        retry = _model_call(
            [{"role": "system", "content": PERSONA + ANSWER_RULES},
             {"role": "user", "content": text}],
            max_tokens=min(max_tokens, 400),
            temperature=0.35,
        )
        if not retry:
            return obj
        try:
            fixed = retry["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError, TypeError):
            return obj
        if fixed and not looks_degenerate(fixed):
            log.audit("api.degenerate_repaired", chars=len(content))
            obj["choices"][0]["message"]["content"] = fixed
        return obj

    def _reply_simple(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        stream: bool,
        completion_id: str,
        created: int,
        user_text: str,
    ) -> None:
        """寒暄/身份类问句：本地直答，输出走正常 OpenAI 形状。"""
        obj = _model_call(messages, max_tokens=260, temperature=0.4)
        content = ""
        if obj:
            try:
                content = (obj["choices"][0]["message"].get("content") or "").strip()
            except (KeyError, IndexError, TypeError):
                content = ""
        if not content or looks_degenerate(content):
            content = _FALLBACK_REPLY

        if not stream:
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
            return

        def chunk(delta: Dict[str, Any], finish: Any = None) -> Dict[str, Any]:
            return {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(
                f"data: {json.dumps(chunk({'role': 'assistant', 'content': ''}), ensure_ascii=False)}\n\n".encode()
            )
            for i in range(0, len(content), 16):
                piece = chunk({"content": content[i:i + 16]})
                self.wfile.write(f"data: {json.dumps(piece, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(
                f"data: {json.dumps(chunk({}, 'stop'), ensure_ascii=False)}\n\n".encode()
            )
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return

    def _rewrite_sse_line(self, line: str) -> str:
        """把 llama-server 返回的本地模型路径改写成对外模型 ID。"""
        if '"model"' not in line:
            return line
        try:
            obj = json.loads(line[5:].strip())
        except (json.JSONDecodeError, ValueError):
            return line
        obj["model"] = "chunxiao-flash"
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n"

    def _send_raw(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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

        # 寒暄/身份类短问先拦下：不喂 harness 上下文，直接自然回应。
        # 这是「输入你好，回一堆 ## Primary Request 摘要」的根治入口。
        simple = simple_chat_messages(body)
        if simple is not None:
            completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
            created = int(time.time())
            user_text = _last_user_text(messages)
            self._reply_simple(simple, model, stream, completion_id, created, user_text)
            return

        # 默认直通模型：harness 自带工具循环，我们只当模型用。
        if self._passthrough(body, model):
            return

        agent = self._get_agent(session, model)

        # 支持 OpenAI tools 参数：若 harness 传入自己的工具定义，
        # 当前版本忽略（Agent 用内置工具），但保留字段兼容
        _ = body.get("tools")

        # 取最后一条用户消息
        user_text = _last_user_text(messages)
        if not user_text:
            user_text = "请帮我检查一下电脑状态"

        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        created = int(time.time())

        if stream:
            self._send_stream_agent(agent, user_text, model, completion_id, created)
            return

        reply = agent.chat(user_text)
        content = _agent_reply_to_content(reply)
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
