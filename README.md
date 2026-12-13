# Chunxiao-flash

本地离线电脑自检修复系统。当电脑无法向云端大模型发送请求时，它在**完全不联网**的情况下运行，诊断并修复常见 Windows 故障。

## 它是什么

不是一个聊天机器人，而是一个**能调用本机工具的运维代理**。架构是「规则引擎 + 工具调用 + 可选的本地小模型增强 + 离线知识库」：

- **规则引擎**：确定性地从系统状态匹配已知故障，100% 可靠，不依赖任何模型
- **工具层**：真实调用 `ipconfig`、`ping`、`nslookup`、`sc`、`sfc` 等本机命令完成诊断和修复
- **本地模型**（可选）：通过 Ollama 运行 3B/1B 小模型，处理规则覆盖不了的复杂症状，输出结构化工具调用，参数由程序强校验
- **离线 RAG**：纯 Python BM25 检索本地故障处置 SOP，零第三方依赖

**模型是增强项，不是依赖项。** 即使 Ollama 没装、模型文件缺失，规则引擎仍然独立工作，已知故障照常自动修复。

## 核心设计：安全分级

自动修复最怕"越修越坏"，所以所有工具强制分级：

| 级别 | 含义 | 无人值守行为 | 示例 |
|------|------|------------|------|
| READ | 只读诊断 | 直接执行 | ping、ipconfig、服务状态、事件日志 |
| L1 | 低风险 | **自动执行**，带冷却时间和单次上限 | 刷新 DNS、重启白名单服务、清临时文件、续租 IP |
| L2 | 中风险 | **只告警，等你确认** | 重置 Winsock、SFC 系统文件扫描 |
| L3 | 高风险 | **只生成人工步骤，绝不执行** | 系统还原、注册表、引导修复、驱动回滚 |

补充安全措施：
- 命令用列表传参，绝不 `shell=True`，杜绝命令注入
- L2/L3 需显式 `--yes` 或桌面弹窗确认
- 参数强校验（如服务名必须匹配白名单正则）
- 修复后自动复检，失败则记录并升级，不反复重试
- 所有动作写入 `logs/` 审计日志

## 功能

- 无人值守定时巡检（网络/DNS/服务/磁盘/系统日志）
- 开机自启（Windows 计划任务）
- 桌面端图形界面 + 命令行双入口
- 症状自然语言诊断
- 工具直接调用（调试用）
- 离线知识库检索

## 目录结构

```
Chunxiao-flash/
├── app/
│   ├── core/
│   │   ├── config.py      # 配置管理
│   │   ├── logger.py      # 审计日志
│   │   ├── tools.py       # 工具注册表（诊断/修复命令）
│   │   ├── rules.py       # 规则引擎（兜底核心）
│   │   ├── rag.py         # BM25 离线检索
│   │   ├── llm.py         # Ollama 本地模型客户端
│   │   ├── engine.py      # 编排引擎
│   │   └── daemon.py      # 无人值守守护 + 计划任务
│   ├── cli.py             # 命令行入口
│   ├── desktop.py         # PySide6 桌面端
│   └── main.py            # 统一入口
├── kb/                    # 离线故障处置 SOP
├── scripts/               # 启动与部署脚本
├── tests/                 # 单元测试
├── config.json            # 配置文件
└── requirements.txt
```

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.10+（安装时勾选 Add to PATH）
- 可选：Ollama（用于模型增强，约需额外 3GB 空间）

### 安装

1. 克隆仓库到 D 盘：
   ```bat
   git clone https://github.com/lin612320/Chunxiao-flash.git D:\Chunxiao-flash
   cd /d D:\Chunxiao-flash
   ```
2. 首次部署（需联网一次，安装依赖、可选拉取模型）：
   ```bat
   scripts\setup.bat
   ```

### 使用

```bat
scripts\start.bat          :: 启动桌面端
scripts\start-daemon.bat   :: 前台运行无人值守守护
scripts\cli.bat patrol     :: 立即巡检一次（自动修复 L1）
scripts\cli.bat patrol --no-fix   :: 只巡检不修复
scripts\cli.bat diagnose 电脑连不上网    :: 诊断症状
scripts\cli.bat tools      :: 列出所有工具
scripts\cli.bat call flush_dns   :: 直接调用工具
scripts\cli.bat status     :: 查看系统状态
```

开机自启（需管理员身份）：
```bat
scripts\cli.bat service install
```

### 配置

编辑 `config.json`：

- `daemon.interval_seconds`：巡检间隔（默认 300 秒）
- `daemon.auto_fix_safe`：是否自动修复 L1（默认 true）
- `safety.auto_whitelist`：允许自动执行的 L1 工具白名单
- `safety.max_auto_fixes_per_run`：单次巡检最多修复数（默认 3）
- `safety.cooldown_minutes`：同一工具冷却时间（默认 15 分钟）
- `model.primary`：本地模型名（如 `qwen2.5:3b`）

## 关于本地模型

推荐配置（在 Ollama 中）：
```bat
ollama pull qwen2.5:3b      :: 主力模型，约 2GB
ollama pull qwen2.5:0.5b    :: 极速模型，约 400MB
```

模型在本项目中的职责**仅限于**：识别复杂症状并选择工具。它不直接输出执行命令，参数全部由程序校验后才可能执行。这样即使小模型判断错误，也不会真的破坏系统。

如果你不安装 Ollama，系统在 `model_available: false` 状态下依然完整可用——规则引擎覆盖 DNS 失败、网关不通、服务停止、磁盘不足、Winsock 异常、系统文件错误等常见故障。

## 能处理 / 不能处理

**能处理**：DNS 故障、IP 获取失败、网络服务停止、磁盘临时文件清理、系统文件扫描、Winsock 重置（需确认）、基于事件日志的常见错误诊断。

**不能处理**：硬件物理损坏、开不了机（系统未启动则本程序无法运行）、需要联网下载驱动的场景、复杂的第三方软件冲突。

遇到无法处理的情况，系统会明确告知并给出人工处置建议，不会强行修复。

## 测试

```bat
python tests\test_core.py
```

测试用 mock 隔离了系统命令，验证规则匹配、安全分级、模型降级等核心逻辑。

## 许可证

MIT
