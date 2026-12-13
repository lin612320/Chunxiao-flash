"""规则引擎：确定性故障匹配，不依赖模型，永远可用。

每条规则声明：
  when:   触发条件（基于诊断结果的谓词）
  actions: 要执行的工具序列（L1 自动 / L2 告警）
这是断网救急的第一道防线——即使 Ollama 完全没装，已知故障照样能自动修。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List

from .logger import get_logger
from .tools import LEVEL_L1, LEVEL_L2, ToolResult

log = get_logger()


@dataclass
class Signal:
    """一次巡检采集到的信号集合。"""
    facts: Dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.facts.get(key, default)


@dataclass
class Rule:
    id: str
    name: str
    severity: str
    when: Callable[[Signal], bool]
    actions: List[Dict[str, Any]]
    explain: str


RULES: List[Rule] = [
    Rule(
        id="dns_resolve_failed",
        name="DNS 解析失败",
        severity="high",
        when=lambda s: s.get("dns_ok") is False,
        actions=[
            {"tool": "flush_dns", "level": LEVEL_L1},
            {"tool": "dns_resolve", "level": "READ"},
        ],
        explain="域名解析失败，通常刷新 DNS 缓存即可恢复。",
    ),
    Rule(
        id="gateway_unreachable",
        name="网关不可达",
        severity="high",
        when=lambda s: s.get("ping_gateway_ok") is False,
        actions=[
            {"tool": "release_renew_ip", "level": LEVEL_L1},
            {"tool": "ping_gateway", "level": "READ"},
        ],
        explain="到网关不通，尝试重新获取 IP 租约。",
    ),
    Rule(
        id="dns_service_stopped",
        name="DNS 客户端服务停止",
        severity="high",
        when=lambda s: s.get("dnscache_running") is False,
        actions=[
            {"tool": "restart_safe_service", "level": LEVEL_L1, "params": {"service": "Dnscache"}},
        ],
        explain="DNS 客户端服务未运行，将其重启。",
    ),
    Rule(
        id="dhcp_service_stopped",
        name="DHCP 服务停止",
        severity="medium",
        when=lambda s: s.get("dhcp_running") is False,
        actions=[
            {"tool": "restart_safe_service", "level": LEVEL_L1, "params": {"service": "Dhcp"}},
        ],
        explain="DHCP 客户端服务未运行，自动获取 IP 会失败，将其重启。",
    ),
    Rule(
        id="low_disk_space",
        name="磁盘空间不足",
        severity="medium",
        when=lambda s: s.get("low_disk") is True,
        actions=[
            {"tool": "clear_temp_files", "level": LEVEL_L1},
        ],
        explain="系统盘空间低于 10%，清理临时文件释放空间。",
    ),
    Rule(
        id="winsock_corrupt",
        name="Winsock 疑似损坏",
        severity="high",
        when=lambda s: s.get("winsock_suspect") is True,
        actions=[
            {"tool": "reset_winsock", "level": LEVEL_L2},
        ],
        explain="网络协议栈异常，需要重置 Winsock（中风险，需确认）。",
    ),
    Rule(
        id="system_file_corrupt",
        name="系统文件疑似损坏",
        severity="medium",
        when=lambda s: s.get("sysfile_suspect") is True,
        actions=[
            {"tool": "sfc_scan", "level": LEVEL_L2},
        ],
        explain="事件日志显示系统文件错误，建议运行 SFC 扫描（需确认）。",
    ),
]


@dataclass
class Finding:
    rule_id: str
    name: str
    severity: str
    explain: str
    actions: List[Dict[str, Any]]


def evaluate(signal: Signal) -> List[Finding]:
    """评估所有规则，返回命中的故障列表。"""
    findings: List[Finding] = []
    for rule in RULES:
        try:
            if rule.when(signal):
                findings.append(Finding(rule.id, rule.name, rule.severity, rule.explain, rule.actions))
        except Exception as exc:  # 规则本身出错不能拖垮巡检
            log.error("rule.evaluate_failed", rule=rule.id, error=str(exc))
    return findings


def build_signal(tool_results: Dict[str, ToolResult]) -> Signal:
    """把工具采集结果翻译成规则可判断的 facts。"""
    facts: Dict[str, Any] = {}

    dns = tool_results.get("dns_resolve")
    if dns is not None:
        facts["dns_ok"] = dns.ok

    ping = tool_results.get("ping_gateway")
    if ping is not None:
        facts["ping_gateway_ok"] = ping.ok

    disk = tool_results.get("disk_space")
    if disk is not None:
        facts["low_disk"] = any(d["pct"] < 10 for d in disk.detail.get("disks", []))

    for key, service in (("dnscache_running", "Dnscache"), ("dhcp_running", "Dhcp")):
        r = tool_results.get(f"service_status:{service}")
        if r is not None:
            facts[key] = r.detail.get("running")

    event = tool_results.get("event_log")
    if event is not None:
        raw = event.detail.get("raw", "")
        facts["winsock_suspect"] = any(k in raw for k in ("Winsock", "10013", "10022"))
        facts["sysfile_suspect"] = any(k in raw for k in ("Winlogon", "SFC", "系统文件"))

    return Signal(facts)
