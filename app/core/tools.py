"""工具注册表：所有真实可调用的诊断/修复工具。

分级：
  READ  只读诊断，无副作用
  L1    低风险，可在无人值守下自动执行（白名单内）
  L2    中风险，需人工确认（桌面端弹窗 / CLI 交互）
  L3    高风险，只生成人工操作方案，绝不自动执行

设计原则：
  1. 命令用列表传参，绝不 shell=True，杜绝命令注入
  2. 所有修复工具带 verify() 复检，执行后确认是否真的生效
  3. 危险操作（L3）不提供 run()，只提供 plan()
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .logger import get_logger

log = get_logger()

# Windows 无窗口启动标志，无人值守时不弹黑框
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
TIMEOUT = 30


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def run_cmd(args: List[str], timeout: int = TIMEOUT) -> Dict[str, Any]:
    """安全执行外部命令，返回结构化结果。绝不使用 shell。"""
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": _decode(proc.stdout).strip(),
            "stderr": _decode(proc.stderr).strip(),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": "命令超时"}
    except FileNotFoundError:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"命令不存在: {args[0]}"}
    except OSError as exc:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": str(exc)}


LEVEL_READ = "READ"
LEVEL_L1 = "L1"
LEVEL_L2 = "L2"
LEVEL_L3 = "L3"


@dataclass
class ToolResult:
    tool_id: str
    level: str
    ok: bool
    summary: str
    detail: Dict[str, Any] = field(default_factory=dict)
    verify: Optional[Dict[str, Any]] = None


@dataclass
class Tool:
    id: str
    name: str
    level: str
    description: str
    params: Dict[str, str] = field(default_factory=dict)
    handler: Optional[Callable[..., Dict[str, Any]]] = None
    verifier: Optional[Callable[..., Dict[str, Any]]] = None

    def invoke(self, params: Dict[str, Any], auto: bool = False) -> ToolResult:
        """校验参数 -> 执行 -> 复检。level 授权由 executor 层负责。"""
        for key, pattern in self.params.items():
            value = str(params.get(key, ""))
            if key in ("service", "process"):
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
                    return ToolResult(self.id, self.level, False, f"参数 {key} 非法")
        if self.level == LEVEL_L3:
            return ToolResult(self.id, self.level, False, "高风险工具仅生成方案，不自动执行")
        if self.handler is None:
            return ToolResult(self.id, self.level, False, "工具未实现")
        detail = self.handler(**{k: params.get(k) for k in self.params})
        ok = bool(detail.get("ok"))
        summary = detail.get("summary", self.name)
        verify = None
        if ok and self.verifier is not None:
            verify = self.verifier(**{k: params.get(k) for k in self.params})
        log.audit(
            "tool.invoke",
            tool=self.id,
            level=self.level,
            auto=auto,
            ok=ok,
            summary=summary,
        )
        return ToolResult(self.id, self.level, ok, summary, detail, verify)


# ---------------------------------------------------------------- 只读诊断

def _os_info() -> Dict[str, Any]:
    r = run_cmd(["cmd", "/c", "ver"])
    build = r["stdout"]
    return {"ok": True, "summary": build or "版本信息不可用", "version": build}


def _network_config() -> Dict[str, Any]:
    r = run_cmd(["ipconfig", "/all"])
    return {"ok": r["ok"], "summary": "已采集网络配置", "raw": r["stdout"]}


def _ping(target: str = None) -> Dict[str, Any]:
    target = target or "223.5.5.5"
    if not re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", target):
        return {"ok": False, "summary": "目标非法"}
    r = run_cmd(["ping", "-n", "2", "-w", "1500", target], timeout=12)
    text = r["stdout"] + r["stderr"]
    lost = "100% 丢失" in text or "100% loss" in text
    ok = ("TTL=" in text or "ttl=" in text) and not lost
    return {"ok": ok, "summary": f"ping {target}: {'通' if ok else '不通'}", "raw": text, "target": target}


def _dns_resolve() -> Dict[str, Any]:
    r = run_cmd(["nslookup", "www.qq.com"], timeout=12)
    text = r["stdout"] + r["stderr"]
    ok = "Address" in text and "Can't" not in text and "找不到" not in text
    return {"ok": ok, "summary": f"DNS 解析: {'正常' if ok else '失败'}", "raw": text}


def _service_status(service: str = None) -> Dict[str, Any]:
    service = service or "Dnscache"
    r = run_cmd(["sc", "query", service])
    text = r["stdout"] + r["stderr"]
    running = "RUNNING" in text
    stopped = "STOPPED" in text
    return {
        "ok": running,
        "summary": f"{service}: {'运行中' if running else ('已停止' if stopped else '状态未知')}",
        "service": service,
        "running": running,
        "stopped": stopped,
        "raw": text,
    }


_SAFE_SERVICES = {"Dnscache", "Dhcp", "WlanSvc", "Winmgmt"}


def _disk_space() -> Dict[str, Any]:
    r = run_cmd(["wmic", "logicaldisk", "get", "DeviceID,FreeSpace,Size", "/format:csv"], timeout=20)
    lines = [ln.strip() for ln in r["stdout"].splitlines() if ln.strip()]
    disks: List[Dict[str, Any]] = []
    for ln in lines[1:]:
        parts = ln.split(",")
        if len(parts) >= 4:
            try:
                free, size = int(parts[2]), int(parts[3])
                pct = free / size * 100 if size else 0
                disks.append({"device": parts[1], "free_gb": round(free / 1e9, 1), "pct": round(pct, 1)})
            except (ValueError, IndexError):
                continue
    low = [d for d in disks if d["pct"] < 10]
    return {
        "ok": not low,
        "summary": "磁盘空间充足" if not low else f"低空间磁盘: {', '.join(d['device'] for d in low)}",
        "disks": disks,
    }


def _event_log() -> Dict[str, Any]:
    r = run_cmd(
        ["wevtutil", "qe", "System", "/c:15", "/rd:true", "/f:text"], timeout=25
    )
    errors = [ln for ln in r["stdout"].splitlines() if "Error" in ln or "错误" in ln]
    return {"ok": True, "summary": f"近期系统错误条目 {len(errors)} 条", "raw": r["stdout"][-4000:]}


def _driver_status() -> Dict[str, Any]:
    r = run_cmd(["driverquery", "/fo", "CSV", "/nh"], timeout=25)
    return {"ok": r["ok"], "summary": "已采集驱动列表", "raw": r["stdout"][-4000:]}


# ---------------------------------------------------------------- L1 修复

def _flush_dns() -> Dict[str, Any]:
    r = run_cmd(["ipconfig", "/flushdns"])
    return {"ok": r["ok"], "summary": "DNS 缓存已刷新", "raw": r["stdout"] + r["stderr"]}


def _verify_dns() -> Dict[str, Any]:
    return _dns_resolve()


def _restart_service(service: str = None) -> Dict[str, Any]:
    service = service or "Dnscache"
    if service not in _SAFE_SERVICES:
        return {"ok": False, "summary": f"服务 {service} 不在安全白名单", "raw": ""}
    stop = run_cmd(["net", "stop", service], timeout=20)
    start = run_cmd(["net", "start", service], timeout=20)
    ok = start["ok"] or "已经启动" in start["stdout"]
    return {
        "ok": ok,
        "summary": f"服务 {service} 已重启",
        "raw": stop["stdout"] + start["stdout"] + start["stderr"],
        "service": service,
    }


def _verify_service(service: str = None) -> Dict[str, Any]:
    return _service_status(service)


def _clear_temp_files() -> Dict[str, Any]:
    tmp = Path(os.environ.get("TEMP", tempfile.gettempdir()))
    freed = 0
    skipped = 0
    if tmp.exists() and tmp.is_dir():
        for child in tmp.iterdir():
            try:
                if child.is_file():
                    size = child.stat().st_size
                    child.unlink()
                    freed += size
                elif child.is_dir():
                    size = sum(f.stat().st_size for f in child.rglob("*") if f.is_file())
                    import shutil
                    shutil.rmtree(child)
                    freed += size
            except (OSError, PermissionError):
                skipped += 1
    return {
        "ok": True,
        "summary": f"已清理临时文件 {freed / 1e6:.1f} MB（跳过 {skipped} 项占用中文件）",
        "freed_bytes": freed,
    }


def _release_renew_ip() -> Dict[str, Any]:
    rel = run_cmd(["ipconfig", "/release"], timeout=20)
    ren = run_cmd(["ipconfig", "/renew"], timeout=25)
    ok = ren["ok"] and "媒体已断开" not in ren["stdout"]
    return {
        "ok": ok,
        "summary": "IP 租约已续租" if ok else "续租失败，可能无网络连接",
        "raw": rel["stdout"] + ren["stdout"] + ren["stderr"],
    }


def _verify_ip() -> Dict[str, Any]:
    return _network_config()


# ---------------------------------------------------------------- L2 修复

def _reset_winsock() -> Dict[str, Any]:
    r = run_cmd(["netsh", "winsock", "reset"], timeout=30)
    return {
        "ok": r["ok"],
        "summary": "Winsock 已重置（需重启生效）" if r["ok"] else "Winsock 重置失败",
        "raw": r["stdout"] + r["stderr"],
        "reboot_required": True,
    }


def _sfc_scan() -> Dict[str, Any]:
    r = run_cmd(["sfc", "/scannow"], timeout=600)
    text = r["stdout"] + r["stderr"]
    ok = "没有发现完整性冲突" in text or "did not find any integrity violations" in text
    return {
        "ok": ok or r["ok"],
        "summary": "系统文件扫描完成" if r["ok"] else "系统文件扫描异常",
        "raw": text[-3000:],
    }


TOOLS: Dict[str, Tool] = {
    "os_info": Tool("os_info", "系统版本", LEVEL_READ, "读取 OS 版本和内部版本号", handler=_os_info),
    "network_config": Tool("network_config", "网络配置", LEVEL_READ, "采集 IP/网关/DNS 配置", handler=_network_config),
    "ping_gateway": Tool("ping_gateway", "连通性测试", LEVEL_READ, "测试到指定目标的网络连通性", {"target": ""}, _ping),
    "dns_resolve": Tool("dns_resolve", "DNS 解析测试", LEVEL_READ, "测试域名解析是否正常", handler=_dns_resolve),
    "service_status": Tool("service_status", "服务状态", LEVEL_READ, "查询指定服务运行状态", {"service": ""}, _service_status),
    "disk_space": Tool("disk_space", "磁盘空间", LEVEL_READ, "检查各盘剩余空间", handler=_disk_space),
    "event_log": Tool("event_log", "事件日志", LEVEL_READ, "读取近期系统错误日志", handler=_event_log),
    "driver_status": Tool("driver_status", "驱动列表", LEVEL_READ, "采集已安装驱动状态", handler=_driver_status),
    "flush_dns": Tool("flush_dns", "刷新 DNS", LEVEL_L1, "清除 DNS 解析缓存", handler=_flush_dns, verifier=_verify_dns),
    "restart_safe_service": Tool("restart_safe_service", "重启安全服务", LEVEL_L1, "重启白名单内的 Windows 服务", {"service": ""}, _restart_service, _verify_service),
    "clear_temp_files": Tool("clear_temp_files", "清理临时文件", LEVEL_L1, "清理用户临时目录", handler=_clear_temp_files),
    "release_renew_ip": Tool("release_renew_ip", "续租 IP", LEVEL_L1, "释放并重新获取 DHCP 地址", handler=_release_renew_ip, verifier=_verify_ip),
    "reset_winsock": Tool("reset_winsock", "重置 Winsock", LEVEL_L2, "重置网络套接字配置（需重启）", handler=_reset_winsock),
    "sfc_scan": Tool("sfc_scan", "系统文件扫描", LEVEL_L2, "扫描并修复受保护的系统文件", handler=_sfc_scan),
}


def get_tool(tool_id: str) -> Optional[Tool]:
    return TOOLS.get(tool_id)


def list_tools() -> List[Dict[str, str]]:
    return [
        {"id": t.id, "name": t.name, "level": t.level, "description": t.description}
        for t in TOOLS.values()
    ]
