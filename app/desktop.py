"""PySide6 桌面端：Agent 对话窗口 + 巡检看板 + 工具调用 + 守护控制。

若 PySide6 未安装，main.py 会自动降级到 CLI，不影响核心功能。
"""
from __future__ import annotations

import json
import sys
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget, QListWidget, QListWidgetItem,
)

from .core import daemon, llm, rag, tools
from .core.agent import Agent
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


class ChatWorker(QThread):
    """后台跑 Agent 对话，避免阻塞 UI。"""
    finished = Signal(dict)

    def __init__(self, agent: Agent, text: str, auto_confirm: bool) -> None:
        super().__init__()
        self.agent = agent
        self.text = text
        self.auto_confirm = auto_confirm

    def run(self) -> None:
        try:
            reply = self.agent.chat(self.text, auto_confirm=self.auto_confirm)
            self.finished.emit(reply.to_dict())
        except Exception as exc:
            self.finished.emit({"text": f"对话出错: {exc}", "trace": [], "pending_confirm": []})


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Chunxiao-flash · 本地离线运维 Agent")
        self.resize(1000, 720)
        self.agent = Agent()
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self._build_chat_tab()
        self._build_patrol_tab()
        self._build_tools_tab()
        self._build_settings_tab()

    # ---------------------------------------------------------- 对话页
    def _build_chat_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)

        # 顶部状态栏
        client = llm.create_client()
        models = client.list_models()
        status = "● 模型就绪" if client.available() else "○ 模型未就绪（规则引擎仍可用）"
        self.chat_status = QLabel(f"{status}  |  模型: {', '.join(models) or '未安装'}")
        layout.addWidget(self.chat_status)

        # 对话记录显示区
        self.chat_view = QTextEdit()
        self.chat_view.setReadOnly(True)
        self.chat_view.setFont(QFont("Consolas", 10))
        self.chat_view.setPlaceholderText(
            "像和正常 Agent 对话一样描述你的电脑问题，例如：\n"
            "「我连不上网了，帮我看看怎么回事」\n\n"
            "工具调用会以 ⚙ 符号显示，执行结果以 ✓ / ✗ 显示。"
        )
        self._append_bubble(
            "assistant",
            "你好，我是 Chunxiao-flash，运行在本地的离线运维 Agent。\n"
            "告诉我电脑出了什么问题，我会调用本机工具帮你诊断和修复。\n"
            "所有操作都在本机完成，不联网。",
        )
        layout.addWidget(self.chat_view)

        # 输入区
        row = QHBoxLayout()
        self.chat_input = QPlainTextEdit()
        self.chat_input.setPlaceholderText("输入你的问题，Ctrl+Enter 发送...")
        self.chat_input.setMaximumHeight(80)
        row.addWidget(self.chat_input)
        btn_col = QVBoxLayout()
        self.btn_send = QPushButton("发送")
        self.btn_send.clicked.connect(self.on_send)
        self.btn_clear = QPushButton("清空对话")
        self.btn_clear.clicked.connect(self.on_clear_chat)
        btn_col.addWidget(self.btn_send)
        btn_col.addWidget(self.btn_clear)
        row.addLayout(btn_col)
        layout.addLayout(row)

        # 选项
        opt = QHBoxLayout()
        self.auto_confirm_check = QCheckBox("自动确认 L2 风险操作（谨慎）")
        opt.addWidget(self.auto_confirm_check)
        opt.addStretch()
        layout.addLayout(opt)

        self.tabs.addTab(w, "💬 对话")

        # Ctrl+Enter 发送
        self.chat_input.keyPressEvent = self._chat_key_press

    def _chat_key_press(self, event) -> None:
        if event.key() == Qt.Key_Return and event.modifiers() & Qt.ControlModifier:
            self.on_send()
        else:
            QPlainTextEdit.keyPressEvent(self.chat_input, event)

    def _append_bubble(self, role: str, text: str) -> None:
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        prefix = "🧑 你" if role == "user" else "🤖 Chunxiao"
        self.chat_view.setTextColor(QApplication.palette().text().color())
        cursor.insertText(f"\n{prefix}:\n")
        cursor.insertText(text)
        cursor.insertText("\n")
        self.chat_view.setTextCursor(cursor)
        self.chat_view.ensureCursorVisible()

    def on_send(self) -> None:
        text = self.chat_input.toPlainText().strip()
        if not text:
            return
        self._append_bubble("user", text)
        self.chat_input.clear()
        self.btn_send.setEnabled(False)
        self.btn_send.setText("处理中...")

        self.worker = ChatWorker(self.agent, text, self.auto_confirm_check.isChecked())
        self.worker.finished.connect(self._on_chat_done)
        self.worker.start()

    def _on_chat_done(self, reply: dict) -> None:
        # 逐条渲染工具调用轨迹
        for event in reply.get("trace", []):
            sym = event.get("symbol", "")
            kind = event.get("kind", "")
            text = event.get("text", "")
            if kind == "tool":
                self._append_line(f"  {sym} {text}")
            elif kind == "result":
                self._append_line(f"     {sym} {text}")
            elif kind == "confirm":
                self._append_line(f"  {sym} {text}")
        self._append_bubble("assistant", reply.get("text", ""))

        pending = reply.get("pending_confirm", [])
        if pending:
            names = ", ".join(p["tool"] for p in pending)
            msg = QMessageBox.question(
                self, "风险操作确认",
                f"以下操作需要确认后执行：{names}\n\n是否授权执行？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if msg == QMessageBox.Yes:
                cont = self.agent.confirm_and_continue(pending)
                self._append_bubble("assistant", cont.text)

        self.btn_send.setEnabled(True)
        self.btn_send.setText("发送")

    def _append_line(self, text: str) -> None:
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.insertText(text + "\n")
        self.chat_view.setTextCursor(cursor)
        self.chat_view.ensureCursorVisible()

    def on_clear_chat(self) -> None:
        self.chat_view.clear()
        self.agent.reset()
        self._append_bubble("assistant", "对话已清空。有什么电脑问题需要帮忙？")

    # ---------------------------------------------------------- 巡检页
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

    def on_patrol(self) -> None:
        self.btn_patrol.setEnabled(False)
        self.patrol_view.setPlainText("巡检中...\n")
        self.worker2 = PatrolWorker(self.auto_check.isChecked())
        self.worker2.progress.connect(lambda s: self.patrol_view.setPlainText(s + "\n"))
        self.worker2.finished.connect(self._on_patrol_done)
        self.worker2.start()

    def _on_patrol_done(self, text: str) -> None:
        self.patrol_view.setPlainText(text)
        self.btn_patrol.setEnabled(True)

    # ---------------------------------------------------------- 工具页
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

    # ---------------------------------------------------------- 设置页
    def _build_settings_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        client = llm.create_client()
        status = "就绪" if client.available() else "未就绪（规则引擎仍可独立工作）"
        layout.addWidget(QLabel(f"本地模型：{status}"))
        layout.addWidget(QLabel(f"已安装模型：{', '.join(client.list_models()) or '无'}"))
        layout.addWidget(QLabel(f"知识库片段：{len(rag.get_index().chunks)} 条"))
        layout.addWidget(QLabel(f"守护任务：{daemon.task_status()}"))
        layout.addWidget(QLabel(f"数据目录：{ROOT}"))
        layout.addWidget(QLabel("API 服务：运行 scripts\\start-api.bat 后，用 OpenAI 兼容格式接入 harness"))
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
        ok = daemon.install_task() if action == "install" else daemon.uninstall_task()
        QMessageBox.information(self, "开机自启", "操作成功" if ok else "操作失败，请以管理员身份运行")


def main() -> int:
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    return app.exec()
