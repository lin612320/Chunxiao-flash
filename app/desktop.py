"""PySide6 桌面端：巡检看板 + 症状诊断 + 工具调用确认弹窗 + 守护控制。

若 PySide6 未安装，main.py 会自动降级到 CLI，不影响核心功能。
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from .core import daemon, llm, rag, tools
from .core.config import ROOT
from .core.engine import Engine


class PatrolWorker(QThread):
    finished = Signal(str)
    progress = Signal(str)

    def __init__(self, auto: bool = True) -> None:
        super().__init__()
        self.auto = auto

    def run(self) -> None:
        self.progress.emit("正在采集系统状态...")
        try:
            report = Engine().patrol(auto=self.auto)
            self.finished.emit(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        except Exception as exc:
            self.finished.emit(f"巡检失败: {exc}")


class DiagnoseWorker(QThread):
    finished = Signal(str)

    def __init__(self, text: str, auto: bool) -> None:
        super().__init__()
        self.text = text
        self.auto = auto

    def run(self) -> None:
        try:
            report = Engine().fix_symptom(self.text, auto=self.auto)
            self.finished.emit(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        except Exception as exc:
            self.finished.emit(f"诊断失败: {exc}")


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Chunxiao-flash · 本地自检修复")
        self.resize(920, 680)
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self._build_patrol_tab()
        self._build_diagnose_tab()
        self._build_tools_tab()
        self._build_settings_tab()

    def _build_patrol_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        row = QHBoxLayout()
        self.btn_patrol = QPushButton("立即巡检")
        self.btn_patrol.clicked.connect(self.on_patrol)
        self.auto_check = QCheckBox("自动修复低风险问题")
        self.auto_check.setChecked(True)
        row.addWidget(self.btn_patrol)
        row.addWidget(self.auto_check)
        row.addStretch()
        layout.addLayout(row)
        self.patrol_view = QTextEdit()
        self.patrol_view.setReadOnly(True)
        self.patrol_view.setPlaceholderText("巡检结果将显示在这里。低风险问题自动修复，中高风险仅提示。")
        layout.addWidget(self.patrol_view)
        self.tabs.addTab(w, "系统巡检")

    def _build_diagnose_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        self.symptom_input = QPlainTextEdit()
        self.symptom_input.setPlaceholderText("描述你遇到的问题，例如：电脑连不上网，WiFi 显示已连接但网页打不开")
        self.symptom_input.setMaximumHeight(100)
        layout.addWidget(QLabel("描述症状："))
        layout.addWidget(self.symptom_input)
        row = QHBoxLayout()
        btn = QPushButton("诊断并执行")
        btn.clicked.connect(self.on_diagnose)
        row.addWidget(btn)
        row.addStretch()
        layout.addLayout(row)
        self.diag_view = QTextEdit()
        self.diag_view.setReadOnly(True)
        layout.addWidget(self.diag_view)
        self.tabs.addTab(w, "症状诊断")

    def _build_tools_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        self.tool_combo = QComboBox()
        for t in tools.list_tools():
            self.tool_combo.addItem(f"[{t['level']}] {t['id']} - {t['description']}", t["id"])
        self.param_input = QPlainTextEdit()
        self.param_input.setPlaceholderText("参数，每行一个 key=value，例如：\ntarget=223.5.5.5")
        self.param_input.setMaximumHeight(80)
        btn = QPushButton("调用工具")
        btn.clicked.connect(self.on_call_tool)
        self.tool_view = QTextEdit()
        self.tool_view.setReadOnly(True)
        layout.addWidget(QLabel("工具列表："))
        layout.addWidget(self.tool_combo)
        layout.addWidget(QLabel("参数："))
        layout.addWidget(self.param_input)
        layout.addWidget(btn)
        layout.addWidget(self.tool_view)
        self.tabs.addTab(w, "工具调用")

    def _build_settings_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        client = llm.OllamaClient()
        status = "就绪" if client.available() else "未就绪（规则引擎仍可独立工作）"
        layout.addWidget(QLabel(f"本地模型：{status}"))
        layout.addWidget(QLabel(f"已安装模型：{', '.join(client.list_models()) or '无'}"))
        layout.addWidget(QLabel(f"知识库片段：{len(rag.get_index().chunks)} 条"))
        layout.addWidget(QLabel(f"守护任务：{daemon.task_status()}"))
        layout.addWidget(QLabel(f"数据目录：{ROOT}"))
        row = QHBoxLayout()
        b1 = QPushButton("注册开机自启（管理员）")
        b1.clicked.connect(lambda: self._service("install"))
        b2 = QPushButton("取消开机自启")
        b2.clicked.connect(lambda: self._service("uninstall"))
        row.addWidget(b1)
        row.addWidget(b2)
        row.addStretch()
        layout.addLayout(row)
        layout.addStretch()
        self.tabs.addTab(w, "设置")

    def _service(self, action: str) -> None:
        from .core import daemon as d
        ok = d.install_task() if action == "install" else d.uninstall_task()
        QMessageBox.information(self, "开机自启", "操作成功" if ok else "操作失败，请以管理员身份运行")

    def on_patrol(self) -> None:
        self.btn_patrol.setEnabled(False)
        self.patrol_view.setPlainText("巡检中...\n")
        self.worker = PatrolWorker(self.auto_check.isChecked())
        self.worker.progress.connect(lambda s: self.patrol_view.setPlainText(s + "\n"))
        self.worker.finished.connect(self._on_patrol_done)
        self.worker.start()

    def _on_patrol_done(self, text: str) -> None:
        self.patrol_view.setPlainText(text)
        self.btn_patrol.setEnabled(True)

    def on_diagnose(self) -> None:
        text = self.symptom_input.toPlainText().strip()
        if not text:
            return
        self.diag_view.setPlainText("诊断中...\n")
        self.worker2 = DiagnoseWorker(text, False)
        self.worker2.finished.connect(lambda s: self.diag_view.setPlainText(s))
        self.worker2.start()

    def on_call_tool(self) -> None:
        tool_id = self.tool_combo.currentData()
        tool = tools.get_tool(tool_id)
        if tool is None:
            return
        if tool.level in ("L2", "L3"):
            reply = QMessageBox.warning(
                self, "风险确认",
                f"{tool.name} 属于 {tool.level} 风险操作，确定执行吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
        params = {}
        for line in self.param_input.toPlainText().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                params[k.strip()] = v.strip()
        res = tool.invoke(params, auto=False)
        self.tool_view.setPlainText(json.dumps(
            {"summary": res.summary, "detail": res.detail, "verify": res.verify},
            ensure_ascii=False, indent=2,
        ))


def main() -> int:
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    return app.exec()
