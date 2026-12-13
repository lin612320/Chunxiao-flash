"""Agent 与 API 逻辑测试：用 mock 隔离本地模型，验证工具调用循环。"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import llm
from app.core.agent import Agent
from app.core.tools import ToolResult
from app.api.server import _trace_to_markdown, _agent_reply_to_content


def test_trace_to_markdown():
    trace = [
        {"kind": "tool", "symbol": "⚙", "text": "调用工具 dns_resolve（READ）"},
        {"kind": "result", "symbol": "✓", "text": "DNS 解析: 失败"},
        {"kind": "confirm", "symbol": "⚠", "text": "需要确认"},
        {"kind": "answer", "symbol": "●", "text": "最终回答"},
    ]
    md = _trace_to_markdown(trace)
    assert "⚙" in md and "✓" in md and "⚠" in md
    assert "最终回答" not in md, "answer 不应重复出现在轨迹区"
    print("  [OK] 轨迹转 markdown 含符号")


def test_agent_tool_loop():
    """模型先返回工具调用，再返回最终回答。"""
    from app.core.agent import AgentReply

    call = llm.ToolCall(id="c1", name="dns_resolve", arguments={})
    responses = [
        llm.ChatResponse("我先检查一下 DNS。", [call]),
        llm.ChatResponse("检查完成，DNS 正常。", []),
    ]
    agent = Agent()
    with patch.object(llm.LlamaCppClient, "available", return_value=True), \
         patch.object(llm.LlamaCppClient, "chat", side_effect=responses), \
         patch.object(Agent, "_execute_tool", return_value=ToolResult("dns_resolve", "READ", True, "DNS 正常")):
        reply = agent.chat("帮我看看网络")

    symbols = [t.symbol for t in reply.trace]
    assert "⚙" in symbols and "✓" in symbols and "●" in symbols, symbols
    assert reply.model_used
    assert reply.text == "检查完成，DNS 正常。"
    print("  [OK] Agent 工具调用循环与符号轨迹")


def test_agent_l2_confirm():
    """L2 工具应进入待确认，不自动执行。"""
    call = llm.ToolCall(id="c1", name="reset_winsock", arguments={})
    responses = [
        llm.ChatResponse("需要重置 Winsock。", [call]),
        llm.ChatResponse("已取消。", []),
    ]
    executed = []
    agent = Agent()
    with patch.object(llm.LlamaCppClient, "available", return_value=True), \
         patch.object(llm.LlamaCppClient, "chat", side_effect=responses), \
         patch.object(Agent, "_execute_tool", side_effect=lambda c: executed.append(c.name) or ToolResult(c.name, "L2", True, "ok")):
        reply = agent.chat("网络坏了")

    assert any(t.kind == "confirm" and t.symbol == "⚠" for t in reply.trace)
    assert "reset_winsock" not in executed, "L2 不应在确认前执行"
    assert any(p["tool"] == "reset_winsock" for p in reply.pending_confirm)
    print("  [OK] L2 工具进入确认流程")


def test_agent_fallback():
    """模型不可用时降级到知识库。"""
    agent = Agent()
    with patch.object(llm.LlamaCppClient, "available", return_value=False):
        reply = agent.chat("DNS 失败怎么办")
    assert not reply.model_used
    assert reply.text
    print("  [OK] 模型不可用时 Agent 降级")


def test_reply_to_content():
    from app.core.agent import AgentReply, TraceEvent
    reply = AgentReply("最终答案", [
        TraceEvent("tool", "⚙", "调用 dns_resolve"),
        TraceEvent("answer", "●", "最终答案"),
    ])
    content = _agent_reply_to_content(reply)
    assert "⚙" in content and "---" in content and "最终答案" in content
    print("  [OK] API 回复含符号轨迹与分隔线")


def test_ollama_tools_schema():
    tools = llm.ollama_tools()
    assert tools and all(t["type"] == "function" for t in tools)
    assert all("name" in t["function"] for t in tools)
    print(f"  [OK] 工具 schema {len(tools)} 个")


if __name__ == "__main__":
    print("运行 Agent/API 测试：")
    test_trace_to_markdown()
    test_agent_tool_loop()
    test_agent_l2_confirm()
    test_agent_fallback()
    test_reply_to_content()
    test_ollama_tools_schema()
    print("\n全部测试通过")
