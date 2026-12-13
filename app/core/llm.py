"""本地模型客户端：通过 Ollama HTTP API 调用本地小模型。

两种模式：
  1. decide()      —— 程序化意图识别（规则引擎兜底用，输出 JSON）
  2. chat()        —— 原生 tool calling 多轮对话（Agent 用）

模型不可用（未装 Ollama / 模型缺失 / 断网）时优雅降级，不影响规则引擎。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from .config import get_config
from .logger import get_logger
from .tools import TOOLS, list_tools

log = get_logger()


@dataclass
class ModelDecision:
    tool_id: str
    params: Dict[str, Any]
    reasoning: str
    confidence: float


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any]


@dataclass
class ChatMessage:
    role: str
    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""


@dataclass
class ChatResponse:
    content: str
    tool_calls: List[ToolCall] = field(default_factory=list)
    done: bool = True


class OllamaClient:
    def __init__(self, model: Optional[str] = None) -> None:
        cfg = get_config()
        self.host = cfg.get("model.host", "http://127.0.0.1:11434").rstrip("/")
        self.model = model or cfg.get("model.primary", "qwen2.5:3b")
        self.timeout = cfg.get("model.timeout_seconds", 120)
        self.temperature = cfg.get("model.temperature", 0.2)
        self.num_ctx = cfg.get("model.num_ctx", 4096)
        self.num_gpu = cfg.get("model.num_gpu", 0)

    def _options(self) -> Dict[str, Any]:
        """统一推理参数：本机为 CPU 推理，必须显式禁用 GPU 并限制上下文，
        否则 qwen2.5:3b 在 Intel 核显环境下会以 exit status 5 加载失败。"""
        return {
            "temperature": self.temperature,
            "num_gpu": self.num_gpu,
            "num_ctx": self.num_ctx,
        }

    def available(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.host}/api/tags", timeout=3) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def list_models(self) -> List[str]:
        try:
            with urllib.request.urlopen(f"{self.host}/api/tags", timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return [m["name"] for m in data.get("models", [])]
        except (urllib.error.URLError, OSError, json.JSONDecodeError, KeyError):
            return []

    def generate(self, prompt: str, system: str = "") -> Optional[str]:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "system": system,
            "stream": False,
            "format": "json",
            "options": self._options(),
        }
        req = urllib.request.Request(
            f"{self.host}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data.get("response")
        except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError) as exc:
            log.warn("llm.generate_failed", error=str(exc))
            return None

    def _post(self, endpoint: str, payload: Dict[str, Any], timeout: Optional[int] = None) -> Optional[Dict[str, Any]]:
        req = urllib.request.Request(
            f"{self.host}{endpoint}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError, TimeoutError) as exc:
            log.warn("llm.post_failed", endpoint=endpoint, error=str(exc))
            return None

    def chat(self, messages: List[ChatMessage], tools: Optional[List[Dict[str, Any]]] = None,
             system: str = "") -> ChatResponse:
        """原生 tool calling 对话（非流式）。

        Ollama /api/chat 支持 tools 参数，模型返回 message.tool_calls。
        """
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        for m in messages:
            item: Dict[str, Any] = {"role": m.role, "content": m.content}
            if m.tool_calls:
                item["tool_calls"] = [
                    {
                        "function": {
                            "name": tc.name,
                            "arguments": tc.arguments,
                        }
                    }
                    for tc in m.tool_calls
                ]
            if m.tool_call_id:
                item["tool_call_id"] = m.tool_call_id
            msgs.append(item)

        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": msgs,
            "stream": False,
            "options": self._options(),
        }
        if tools:
            payload["tools"] = tools

        data = self._post("/api/chat", payload)
        if data is None:
            return ChatResponse("本地模型暂不可用。规则引擎仍可独立处理已知故障。")

        message = data.get("message", {})
        content = message.get("content", "")
        tool_calls = []
        for i, tc in enumerate(message.get("tool_calls", [])):
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append(ToolCall(
                id=tc.get("id") or f"call_{i}",
                name=fn.get("name", ""),
                arguments=args if isinstance(args, dict) else {},
            ))
        return ChatResponse(content, tool_calls, True)

    def chat_stream(self, messages: List[ChatMessage], system: str = "") -> Iterator[str]:
        """流式文本输出（不触发工具，用于纯对话）。"""
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        for m in messages:
            msgs.append({"role": m.role, "content": m.content})
        payload = {
            "model": self.model,
            "messages": msgs,
            "stream": True,
            "options": self._options(),
        }
        req = urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for line in resp:
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    chunk = obj.get("message", {}).get("content", "")
                    if chunk:
                        yield chunk
                    if obj.get("done"):
                        break
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            log.warn("llm.stream_failed", error=str(exc))
            yield "本地模型暂不可用。"


def ollama_tools() -> List[Dict[str, Any]]:
    """把内部工具注册表转成 Ollama function calling 格式。"""
    definitions = []
    for t in TOOLS.values():
        properties = {}
        for name, desc in t.params.items():
            properties[name] = {"type": "string", "description": desc or "参数"}
        definitions.append({
            "type": "function",
            "function": {
                "name": t.id,
                "description": f"[{t.level}] {t.description}",
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": [],
                },
            },
        })
    return definitions


SYSTEM_PROMPT = """你是 Chunxiao-flash，一台 Windows 电脑本地运行的离线运维 Agent。
你可以调用工具来诊断和修复电脑问题。规则：
1. 先调用只读工具（READ）收集信息，再决定修复。
2. L1 工具可直接调用；L2/L3 工具调用前必须在回复中说明风险并征得用户同意。
3. 调用工具后，根据返回结果用自然语言向用户解释发生了什么、结果如何。
4. 用中文回复，简洁清晰。
5. 不要编造工具名称，只能使用提供的工具。"""


DECIDE_SYSTEM_PROMPT = """你是 Chunxiao-flash，一台 Windows 电脑的本地离线运维助手。
你只能从给定工具列表中选择一个工具来解决用户报告的电脑问题。
严格输出 JSON，不要输出任何多余文字，格式：
{"tool":"工具ID","params":{},"reasoning":"简短理由","confidence":0.0-1.0}
如果没有合适的工具，输出 {"tool":"","params":{},"reasoning":"原因","confidence":0}。
禁止编造工具 ID 或参数。"""


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    text = text.strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        obj = json.loads(match.group())
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def decide(symptom: str, context: str = "") -> Optional[ModelDecision]:
    """程序化意图识别（兼容旧接口），返回经过校验的决策。"""
    client = OllamaClient()
    if not client.available():
        log.info("llm.skip", reason="本地模型未就绪，规则引擎独立工作")
        return None
    tool_list = "\n".join(
        f"- {t['id']} [{t['level']}]: {t['description']}" for t in list_tools()
    )
    prompt = f"工具列表：\n{tool_list}\n\n症状：{symptom}\n"
    if context:
        prompt += f"\n已采集信息：\n{context[:1500]}\n"
    prompt += "\n请选择工具并输出 JSON："
    raw = client.generate(prompt, DECIDE_SYSTEM_PROMPT)
    obj = _extract_json(raw)
    if obj is None:
        log.warn("llm.invalid_output", raw=str(raw)[:200])
        return None
    tool_id = str(obj.get("tool", ""))
    if tool_id not in TOOLS:
        log.warn("llm.unknown_tool", tool=tool_id)
        return None
    params = obj.get("params", {})
    if not isinstance(params, dict):
        params = {}
    try:
        confidence = float(obj.get("confidence", 0))
    except (ValueError, TypeError):
        confidence = 0.0
    return ModelDecision(
        tool_id=tool_id,
        params=params,
        reasoning=str(obj.get("reasoning", "")),
        confidence=confidence,
    )
