"""MCP 服务冒烟测试：握手、工具清单、状态查询、权限边界。

用当前解释器拉起子进程跑真实 stdio 协议，验证协议层不缺字段、
stdout 没被日志污染、以及 L2/L3 工具在 MCP 通道被拒绝。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _session(messages) -> list:
    payload = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_server"],
        input=payload.encode("utf-8"),
        cwd=str(ROOT),
        capture_output=True,
        timeout=240,
    )
    out = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        out.append(json.loads(line))
    return out


def test_handshake_and_list():
    responses = _session([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ])
    ids = [r.get("id") for r in responses]
    assert ids == [1, 2], f"通知不应产生响应，实际 id 序列 {ids}"

    init = responses[0]["result"]
    assert init["serverInfo"]["name"] == "chunxiao-flash"
    assert "tools" in init["capabilities"]

    names = [t["name"] for t in responses[1]["result"]["tools"]]
    assert set(names) == {"chunxiao_chat", "chunxiao_patrol", "chunxiao_run_tool", "chunxiao_status"}
    print("  [OK] MCP 握手与工具清单")


def test_status_and_permission():
    responses = _session([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "chunxiao_status", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "chunxiao_run_tool",
                    "arguments": {"tool_id": "sfc_scan"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "chunxiao_run_tool",
                    "arguments": {"tool_id": "flush_dns", "allow_fix": False}}},
    ])
    by_id = {r.get("id"): r for r in responses}

    status = by_id[2]["result"]["content"][0]["text"]
    assert "可用工具" in status and "知识库片段" in status

    l2 = by_id[3]["result"]
    assert l2["isError"] is True and "L2" in l2["content"][0]["text"]

    l1_no_auth = by_id[4]["result"]
    assert l1_no_auth["isError"] is True and "allow_fix" in l1_no_auth["content"][0]["text"]
    print("  [OK] 状态查询与 L2/L3 权限边界")


def test_unknown_method():
    responses = _session([
        {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {}},
    ])
    assert "error" in responses[0] or "result" in responses[0]
    print("  [OK] 未知方法不崩")


if __name__ == "__main__":
    print("运行 MCP 协议测试：")
    test_handshake_and_list()
    test_status_and_permission()
    test_unknown_method()
    print("全部测试通过")
