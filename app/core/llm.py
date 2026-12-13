"""本地模型客户端：通过 Ollama HTTP API 调用本地小模型。

关键设计：
  - 模型只负责「意图识别 + 工具选择」，参数由程序强校验
  - 模型不可用（未装 Ollama / 模型缺失 / 断网）时优雅降级，不影响规则引擎
  - 输出强制要求 JSON，解析失败直接丢弃
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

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


class OllamaClient:
    def __init__(self) -> None:
        cfg = get_config()
        self.host = cfg.get("model.host", "http://127.0.0.1:11434").rstrip("/")
        self.model = cfg.get("model.primary", "chunxiao-main:3b")
        self.timeout = cfg.get("model.timeout_seconds", 60)
        self.temperature = cfg.get("model.temperature", 0.2)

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
            "options": {"temperature": self.temperature},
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


SYSTEM_PROMPT = """你是 Chunxiao-flash，一台 Windows 电脑的本地离线运维助手。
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
    """让模型根据症状选择工具，返回经过校验的决策。"""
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
    raw = client.generate(prompt, SYSTEM_PROMPT)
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
