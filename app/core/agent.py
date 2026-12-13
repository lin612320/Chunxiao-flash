"""Agent 对话引擎：ReAct 式工具调用循环 + 自然语言反馈。

对话流程：
  用户消息 -> 模型思考 -> [工具调用] -> 观察结果 -> 模型继续 -> 最终自然语言回答

每一步工具调用都产生结构化的 Trace 事件，供界面用符号展示：
  ◉ 思考 / ⚙ 调用工具 / ✓ 成功 / ✗ 失败 / ⚠ 需确认 / ● 回答

安全：模型只能选工具，参数强校验；L2/L3 需显式授权才执行。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import llm
from .config import get_config
from .logger import get_logger
from .tools import TOOLS, ToolResult, get_tool

log = get_logger()

MAX_TURNS = 6  # 防止工具调用死循环


@dataclass
class TraceEvent:
    """对话轨迹事件，前端用符号渲染。"""
    kind: str          # thought | tool | result | confirm | answer | error
    symbol: str        # ◉ ⚙ ✓ ✗ ⚠ ●
    text: str
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "symbol": self.symbol, "text": self.text, "data": self.data}


@dataclass
class AgentReply:
    text: str
    trace: List[TraceEvent] = field(default_factory=list)
    model_used: bool = False
    pending_confirm: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "trace": [t.to_dict() for t in self.trace],
            "model_used": self.model_used,
            "pending_confirm": self.pending_confirm,
        }


class Agent:
    def __init__(self, model: Optional[str] = None) -> None:
        self.cfg = get_config()
        self.client = llm.create_client(model)
        self.history: List[llm.ChatMessage] = []
        self.authorized_levels = {"L1"}  # 当前会话已授权的风险级别

    def reset(self) -> None:
        self.history.clear()
        self.authorized_levels = {"L1"}

    def authorize(self, levels: List[str]) -> None:
        """用户显式授权更高风险级别（如确认执行 L2）。"""
        self.authorized_levels.update(levels)

    def _execute_tool(self, call: llm.ToolCall) -> ToolResult:
        tool = get_tool(call.name)
        if tool is None:
            return ToolResult(call.name, "?", False, f"未知工具：{call.name}")
        auto = tool.level in self.authorized_levels
        return tool.invoke(call.arguments, auto=auto)

    def chat(self, user_text: str, auto_confirm: bool = False) -> AgentReply:
        """处理一轮用户对话，返回自然语言 + 工具调用轨迹。"""
        reply = AgentReply("")
        if auto_confirm:
            self.authorize(["L1", "L2"])

        if not self.client.available():
            return self._fallback(user_text)

        reply.model_used = True
        self.history.append(llm.ChatMessage(role="user", content=user_text))
        tools_def = llm.ollama_tools()

        for turn in range(MAX_TURNS):
            response = self.client.chat(self.history, tools_def, llm.SYSTEM_PROMPT)

            if response.content:
                reply.trace.append(TraceEvent("thought", "◉", response.content[:300]))

            if not response.tool_calls:
                # 没有工具调用 = 最终回答
                answer = response.content or "（无回复）"
                reply.text = answer
                reply.trace.append(TraceEvent("answer", "●", answer))
                self.history.append(llm.ChatMessage(role="assistant", content=answer))
                break

            assistant_msg = llm.ChatMessage(role="assistant", content=response.content)
            assistant_msg.tool_calls = response.tool_calls
            self.history.append(assistant_msg)

            for call in response.tool_calls:
                tool = get_tool(call.name)
                level = tool.level if tool else "?"
                reply.trace.append(TraceEvent(
                    "tool", "⚙",
                    f"调用工具 {call.name}（{level}）",
                    {"tool": call.name, "level": level, "params": call.arguments},
                ))

                # L2/L3 风险确认
                if level in ("L2", "L3") and level not in self.authorized_levels and not auto_confirm:
                    reply.trace.append(TraceEvent(
                        "confirm", "⚠",
                        f"{call.name} 属于 {level} 风险操作，需要你确认后才能执行",
                        {"tool": call.name, "level": level},
                    ))
                    reply.pending_confirm.append({
                        "tool": call.name, "level": level,
                        "params": call.arguments,
                    })
                    self.history.append(llm.ChatMessage(
                        role="tool", content=f"{call.name} 需要用户确认，未执行。",
                        tool_call_id=call.id,
                    ))
                    continue

                result = self._execute_tool(call)
                if result.ok:
                    reply.trace.append(TraceEvent(
                        "result", "✓", result.summary,
                        {"tool": call.name, "verify": result.verify.ok if result.verify else None},
                    ))
                else:
                    reply.trace.append(TraceEvent("result", "✗", result.summary, {"tool": call.name}))

                obs = result.summary
                if result.verify and not result.verify.ok:
                    obs += "（复检未通过）"
                self.history.append(llm.ChatMessage(
                    role="tool", content=obs, tool_call_id=call.id,
                ))
        else:
            reply.text = "我已完成多轮工具调用，但没有生成最终总结。请查看上面的执行轨迹。"
            reply.trace.append(TraceEvent("answer", "●", reply.text))

        return reply

    def confirm_and_continue(self, pending: List[Dict[str, Any]]) -> AgentReply:
        """用户确认待执行的高风险工具后，继续执行。"""
        self.authorize([p["level"] for p in pending])
        reply = AgentReply("")
        for item in pending:
            call = llm.ToolCall(
                id=f"confirm_{uuid.uuid4().hex[:8]}",
                name=item["tool"],
                arguments=item.get("params", {}),
            )
            result = self._execute_tool(call)
            if result.ok:
                reply.trace.append(TraceEvent("result", "✓", result.summary, {"tool": call.name}))
            else:
                reply.trace.append(TraceEvent("result", "✗", result.summary, {"tool": call.name}))
            self.history.append(llm.ChatMessage(
                role="tool", content=result.summary, tool_call_id=call.id,
            ))
        # 让模型基于结果给出总结
        response = self.client.chat(self.history, llm.ollama_tools(), llm.SYSTEM_PROMPT)
        reply.text = response.content or "操作已执行完成。"
        reply.trace.append(TraceEvent("answer", "●", reply.text))
        reply.model_used = True
        return reply

    def _fallback(self, user_text: str) -> AgentReply:
        """模型不可用时的降级：用规则引擎给出确定性答复。"""
        from . import rag, rules
        from .tools import ToolResult

        reply = AgentReply("")
        hits = rag.retrieve(user_text)
        findings = rules.evaluate(rules.Signal({}))
        if hits:
            parts = [f"本地模型未就绪，但我从离线知识库找到相关处置方案："]
            for i, h in enumerate(hits[:3], 1):
                parts.append(f"\n【{i}】{h['source']}\n{h['text'][:400]}")
                reply.trace.append(TraceEvent("result", "✓", f"知识库命中：{h['source']}", {"score": h["score"]}))
            reply.text = "\n".join(parts)
        else:
            reply.text = (
                "本地模型尚未安装或未启动，当前无法进行自然语言推理。\n"
                "但规则引擎仍可处理已知故障——你可以运行 `scripts\\cli.bat patrol` 做一次自动巡检修复。\n"
                "安装 Ollama 并拉取 qwen2.5:3b 后即可启用完整对话能力。"
            )
        reply.trace.append(TraceEvent("answer", "●", reply.text))
        return reply
