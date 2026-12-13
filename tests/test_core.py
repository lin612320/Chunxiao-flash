"""核心逻辑单元测试：用 mock 隔离系统命令，验证规则/分级/降级逻辑。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unittest.mock import patch

from app.core import rag, rules, tools
from app.core.rules import Signal
from app.core.tools import LEVEL_L1, ToolResult


def test_rule_engine_dns_failure():
    """DNS 失败应命中规则并触发 flush_dns + 复检。"""
    signal = Signal({"dns_ok": False, "ping_gateway_ok": True})
    findings = rules.evaluate(signal)
    ids = [f.rule_id for f in findings]
    assert "dns_resolve_failed" in ids, ids
    finding = next(f for f in findings if f.rule_id == "dns_resolve_failed")
    assert finding.actions[0]["tool"] == "flush_dns"
    assert finding.actions[0]["level"] == LEVEL_L1
    print("  [OK] DNS 失败规则匹配")


def test_rule_engine_low_disk():
    signal = Signal({"low_disk": True})
    findings = rules.evaluate(signal)
    assert any(f.rule_id == "low_disk_space" for f in findings)
    print("  [OK] 磁盘不足规则匹配")


def test_rule_engine_winsock_l2():
    signal = Signal({"winsock_suspect": True})
    findings = rules.evaluate(signal)
    f = next(x for x in findings if x.rule_id == "winsock_corrupt")
    assert f.actions[0]["level"] == "L2", "Winsock 重置必须是 L2 需确认"
    print("  [OK] Winsock 规则为 L2（不自动执行）")


def test_rule_engine_no_false_positive():
    signal = Signal({"dns_ok": True, "ping_gateway_ok": True, "low_disk": False})
    findings = rules.evaluate(signal)
    assert not findings, f"正常状态不应有告警: {findings}"
    print("  [OK] 正常状态无误报")


def test_tool_whitelist_validation():
    """restart_safe_service 应拒绝白名单外服务。"""
    tool = tools.get_tool("restart_safe_service")
    res = tool.invoke({"service": "evil_service"})
    assert res.ok is False, "非法服务名应被拒绝"
    print("  [OK] 工具参数白名单生效")


def test_l3_never_executes():
    """L3 工具绝不能执行。"""
    from app.core.tools import Tool, ToolResult
    t = Tool("x", "test", "L3", "高风险", handler=lambda: {"ok": True})
    res = t.invoke({})
    assert res.ok is False
    print("  [OK] L3 工具拒绝执行")


def test_rag_retrieval():
    hits = rag.retrieve("DNS 解析失败 网页打不开")
    assert hits, "应检索到网络相关知识"
    assert any("network" in h["source"] for h in hits)
    print(f"  [OK] RAG 检索命中 {len(hits)} 条")


def test_engine_auto_l1_only():
    """引擎应只自动执行 L1，L2 进入待确认。"""
    from app.core.engine import Engine
    collected = {
        "dns_resolve": ToolResult("dns_resolve", "READ", False, "DNS 失败", {"ok": False}),
        "ping_gateway:223.5.5.5": ToolResult("ping_gateway", "READ", True, "通"),
        "service_status:Dnscache": ToolResult("service_status", "READ", True, "运行中", {"running": True}),
        "service_status:Dhcp": ToolResult("service_status", "READ", True, "运行中", {"running": True}),
        "disk_space": ToolResult("disk_space", "READ", True, "充足", {"disks": [{"pct": 50}]}),
        "event_log": ToolResult("event_log", "READ", True, "无错误", {"raw": ""}),
    }
    with patch.object(Engine, "_collect", return_value=collected), \
         patch.object(tools.get_tool("flush_dns"), "invoke", return_value=ToolResult("flush_dns", "L1", True, "DNS 已刷新")), \
         patch.object(rules, "RULES", rules.RULES[:1]):
        engine = Engine()
        report = engine.patrol(auto=True)
    assert any(a.tool_id == "flush_dns" and a.auto for a in report.actions), report.to_dict()
    print("  [OK] 引擎自动执行 L1 工具")


def test_engine_l2_pending():
    """L2 工具应进入待确认而非执行。"""
    from app.core.engine import Engine
    from app.core.rules import Finding
    collected = {
        "dns_resolve": ToolResult("dns_resolve", "READ", True, "正常"),
        "event_log": ToolResult("event_log", "READ", True, "有错误", {"raw": "Winsock error 10013"}),
    }
    l2_rule = rules.Rule(
        "test_winsock", "test", "high",
        lambda s: True,
        [{"tool": "reset_winsock", "level": "L2"}],
        "test",
    )
    with patch.object(Engine, "_collect", return_value=collected), \
         patch.object(rules, "RULES", [l2_rule]):
        engine = Engine()
        report = engine.patrol(auto=True)
    assert len(report.actions) == 0, "L2 不应自动执行"
    assert any(p["tool"] == "reset_winsock" for p in report.pending), report.to_dict()
    print("  [OK] L2 工具进入待确认队列")


def test_llm_degrade():
    """模型不可用时 decide 应返回 None 而非崩溃。"""
    with patch("app.core.llm.LlamaCppClient.available", return_value=False):
        result = llm_decide_safe("上网失败")
    assert result is None
    print("  [OK] 模型未就绪时优雅降级")


def llm_decide_safe(text):
    from app.core import llm
    return llm.decide(text)


if __name__ == "__main__":
    print("运行核心逻辑测试：")
    test_rule_engine_dns_failure()
    test_rule_engine_low_disk()
    test_rule_engine_winsock_l2()
    test_rule_engine_no_false_positive()
    test_tool_whitelist_validation()
    test_l3_never_executes()
    test_rag_retrieval()
    test_engine_auto_l1_only()
    test_engine_l2_pending()
    test_llm_degrade()
    print("\n全部测试通过")
