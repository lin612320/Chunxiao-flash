"""编排引擎：串联采集 -> 规则诊断 -> 模型兜底 -> 分级执行 -> 复检。

无人值守时：
  1. 只读工具采集系统状态
  2. 规则引擎匹配已知故障（100% 可靠，不依赖模型）
  3. L1 白名单工具自动执行，带冷却时间和单次上限
  4. L2/L3 只生成待确认事项，绝不自动执行
  5. 全程审计日志
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from . import llm, rag, rules, tools
from .config import get_config
from .logger import get_logger
from .rules import Finding, Signal
from .tools import LEVEL_L1, LEVEL_READ, ToolResult

log = get_logger()

# 巡检采集项：工具ID -> 参数
READ_CHECKS = [
    ("dns_resolve", {}),
    ("ping_gateway", {"target": "223.5.5.5"}),
    ("service_status", {"service": "Dnscache"}),
    ("service_status", {"service": "Dhcp"}),
    ("disk_space", {}),
    ("event_log", {}),
]


@dataclass
class ActionRecord:
    tool_id: str
    level: str
    summary: str
    auto: bool
    ok: bool
    verify_ok: Optional[bool] = None


@dataclass
class PatrolReport:
    timestamp: str
    signal: Dict[str, Any]
    findings: List[Dict[str, Any]] = field(default_factory=list)
    actions: List[ActionRecord] = field(default_factory=list)
    pending: List[Dict[str, Any]] = field(default_factory=list)
    model_used: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "signal": self.signal,
            "findings": self.findings,
            "actions": [
                {"tool": a.tool_id, "level": a.level, "summary": a.summary,
                 "auto": a.auto, "ok": a.ok, "verify_ok": a.verify_ok}
                for a in self.actions
            ],
            "pending": self.pending,
            "model_used": self.model_used,
        }


class Engine:
    def __init__(self) -> None:
        self.cfg = get_config()
        self.last_fix: Dict[str, datetime] = {}

    def _collect(self) -> Dict[str, ToolResult]:
        results: Dict[str, ToolResult] = {}
        for tool_id, params in READ_CHECKS:
            tool = tools.get_tool(tool_id)
            if tool is None:
                continue
            key = f"{tool_id}:{params['service']}" if "service" in params else tool_id
            results[key] = tool.invoke(params)
        return results

    def _allowed(self, tool_id: str, level: str, auto: bool) -> bool:
        if not auto:
            return True
        if level != LEVEL_L1:
            return False
        whitelist = self.cfg.get("safety.auto_whitelist", [])
        return tool_id in whitelist and self.cfg.get("daemon.auto_fix_safe", True)

    def _cooldown_ok(self, tool_id: str) -> bool:
        minutes = self.cfg.get("safety.cooldown_minutes", 15)
        last = self.last_fix.get(tool_id)
        if last is None:
            return True
        return datetime.now() - last > timedelta(minutes=minutes)

    def patrol(self, auto: bool = True) -> PatrolReport:
        """执行一次完整巡检。auto=True 时自动执行 L1 修复。"""
        report = PatrolReport(timestamp=datetime.now().isoformat(timespec="seconds"), signal={})
        results = self._collect()
        report.signal = {k: {"ok": v.ok, "summary": v.summary} for k, v in results.items()}

        signal = rules.build_signal(results)
        findings = rules.evaluate(signal)
        report.findings = [{"id": f.rule_id, "name": f.name, "severity": f.severity, "explain": f.explain} for f in findings]

        # 模型兜底：仅当规则没有覆盖任何问题时，尝试用模型识别复杂症状
        if not findings:
            symptom = "；".join(v.summary for v in results.values() if not v.ok)
            if symptom:
                decision = llm.decide(symptom, str(report.signal))
                if decision and decision.confidence >= 0.6:
                    report.model_used = True
                    findings.append(Finding(
                        "model_suggested", "模型建议", "info", decision.reasoning,
                        [{"tool": decision.tool_id, "level": tools.get_tool(decision.tool_id).level,
                          "params": decision.params}],
                    ))

        max_fixes = self.cfg.get("safety.max_auto_fixes_per_run", 3)
        fix_count = 0

        for finding in findings:
            for action in finding.actions:
                tool_id = action["tool"]
                level = action.get("level", LEVEL_READ)
                tool = tools.get_tool(tool_id)
                if tool is None:
                    continue

                if level == LEVEL_READ:
                    # 只读复检工具：跟随上一个修复动作执行
                    if report.actions and report.actions[-1].ok:
                        res = tool.invoke(action.get("params", {}), auto=auto)
                        report.actions[-1].verify_ok = res.ok
                    continue

                if level == LEVEL_L1 and auto:
                    if not self._allowed(tool_id, level, auto):
                        continue
                    if not self._cooldown_ok(tool_id):
                        log.info("engine.cooldown", tool=tool_id)
                        continue
                    if fix_count >= max_fixes:
                        log.warn("engine.max_fixes", limit=max_fixes)
                        continue
                    res = tool.invoke(action.get("params", {}), auto=True)
                    self.last_fix[tool_id] = datetime.now()
                    fix_count += 1
                    report.actions.append(ActionRecord(
                        tool_id, level, res.summary, True, res.ok,
                        res.verify.ok if res.verify else None,
                    ))
                    if res.verify and not res.verify.ok:
                        log.warn("engine.verify_failed", tool=tool_id)
                else:
                    # L2/L3 或手动模式：只登记待确认，不执行
                    report.pending.append({
                        "tool": tool_id,
                        "level": level,
                        "name": tool.name,
                        "explain": finding.explain,
                        "params": action.get("params", {}),
                    })

        log.info("patrol.complete", findings=len(findings), fixes=fix_count, pending=len(report.pending))
        return report

    def fix_symptom(self, symptom: str, auto: bool = False) -> PatrolReport:
        """针对用户描述的症状做一次诊断（交互模式）。"""
        hits = rag.retrieve(symptom)
        report = PatrolReport(timestamp=datetime.now().isoformat(timespec="seconds"), signal={})
        if not auto:
            decision = llm.decide(symptom)
            if decision and decision.confidence >= 0.5:
                tool = tools.get_tool(decision.tool_id)
                if tool:
                    if tool.level == LEVEL_L1 or not self.cfg.get("safety.require_confirm", True):
                        res = tool.invoke(decision.params, auto=auto)
                        report.actions.append(ActionRecord(
                            decision.tool_id, tool.level, res.summary, auto, res.ok,
                            res.verify.ok if res.verify else None,
                        ))
                    else:
                        report.pending.append({
                            "tool": decision.tool_id, "level": tool.level,
                            "name": tool.name, "explain": decision.reasoning,
                            "params": decision.params,
                        })
                report.model_used = True
        report.findings = [{"source": h["source"], "explain": h["text"][:600]} for h in hits]
        return report
