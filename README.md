# Chunxiao-flash

本地离线电脑自检修复 **Agent**。当电脑无法向云端大模型发送请求时，它在**完全不联网**的情况下运行，用自然语言和你对话，调用本机工具诊断并修复常见 Windows 故障。

## 它是什么

一个运行在本地的运维 Agent，具备四个能力：

- **自然语言对话**：像正常 Agent 一样聊天，描述症状即可，无需记命令
- **工具调用**：真实调用 `ipconfig`、`ping`、`nslookup`、`sc`、`sfc` 等本机命令，执行带符号轨迹（◉ 思考 / ⚙ 调用 / ✓ 成功 / ✗ 失败 / ⚠ 需确认 / ● 回答）
- **OpenAI 兼容 API**：可作为本地模型接入 qoder、dsh、WorkBuddy 等任意 harness
- **无人值守巡检**：后台定时巡检，已知故障自动修复

架构 = **ReAct Agent + 规则引擎 + 工具注册表 + 本地小模型（llama.cpp）+ 离线 BM25 知识库**，既提供 OpenAI 兼容 HTTP API，也提供 **MCP 服务**直接挂进 WorkBuddy / Claude Desktop / Cursor。

**模型是增强项，不是依赖项。** 模型没装或没启动时，规则引擎和知识库仍独立工作，已知故障照常自动修复，对话自动降级为知识库检索答复。

## 核心设计：安全分级

自动修复最怕"越修越坏"，所有工具强制分级：

| 级别 | 含义 | 无人值守行为 | 示例 |
|------|------|------------|------|
| READ | 只读诊断 | 直接执行 | ping、ipconfig、服务状态、事件日志 |
| L1 | 低风险 | **自动执行**，带冷却时间和单次上限 | 刷新 DNS、重启白名单服务、清临时文件、续租 IP |
| L2 | 中风险 | **只告警，等你确认** | 重置 Winsock、SFC 系统文件扫描 |
| L3 | 高风险 | **只生成人工步骤，绝不执行** | 系统还原、注册表、引导修复、驱动回滚 |

补充安全措施：
- 命令用列表传参，绝不 `shell=True`，杜绝命令注入
- L2/L3 需显式确认（桌面弹窗或 API 会话授权）
- 参数强校验（如服务名必须匹配白名单正则）
- 修复后自动复检，失败则记录并升级，不反复重试
- 所有动作写入 `logs/` 审计日志

## 功能入口

| 你想做什么 | 运行哪个脚本 |
|---|---|
| **启动本地模型运行时**（CPU 模式，先运行这个） | `scripts\start-model.bat` |
| **打开桌面端**（对话窗口 + 巡检 + 工具） | `scripts\start.bat` |
| **启动 API 服务**（接入 harness） | `scripts\start-api.bat` |
| **接入 WorkBuddy / Claude Desktop（MCP）** | 见 [docs/MCP.md](docs/MCP.md) |
| **无人值守后台巡检** | `scripts\start-daemon.bat` |
| **命令行对话** | `scripts\cli.bat chat` |
| **命令行巡检** | `scripts\cli.bat patrol` |

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.10+（安装时勾选 Add to PATH）
- 可选：llama.cpp 运行时 + 一个 GGUF 模型（用于完整 Agent 对话和工具调用）

### 安装

```bat
git clone https://github.com/lin612320/Chunxiao-flash.git D:\Chunxiao-flash
cd /d D:\Chunxiao-flash
scripts\setup.bat        :: 首次部署，需联网一次装依赖
```

### 使用对话窗口

双击 `scripts\start.bat`，在「💬 对话」页签直接描述问题：

```
你: 我连不上网了，网页打不开但微信能用

🤖 Chunxiao:
  ⚙ 调用工具 dns_resolve（READ）
     ✓ DNS 解析: 失败
  ⚙ 调用工具 flush_dns（L1）
     ✓ DNS 缓存已刷新

---
我已经帮你刷新了 DNS 缓存。刚检测到域名解析失败，这通常能恢复。
如果还不行，告诉我具体情况，我继续排查。
```

工具调用过程全部以符号显示，你能清楚看到 Agent 做了什么。

### 命令行对话

```bat
scripts\cli.bat chat
```

## 接入 harness（API）

启动 API：
```bat
scripts\start-api.bat
```

然后在任意支持 OpenAI 兼容接口的软件中配置：

```
API Base URL:  http://127.0.0.1:8000/v1
API Key:       chunxiao （任意非空字符串）
Model:         chunxiao-flash
```

模型 ID：`chunxiao-flash` / `chunxiao-flash-fast`（当前都指向同一个 3B 模型，仅作别名）

详细的 Qoder / dsh / WorkBuddy / Python / curl 配置示例见 **[docs/API.md](docs/API.md)**。

API 端点：
- `GET /v1/models`
- `POST /v1/chat/completions`（支持 stream）
- `GET /v1/chunxiao/tools`
- `POST /v1/chunxiao/patrol`
- `GET /health`

### 关于「输入你好，却回了一堆任务总结」

这是小模型接 harness 的典型症状：harness 会把整段 agent 系统提示词、全部历史、
压缩摘要一起发过来（实测有 3.7 万 token 的请求），3B 模型要么被撑爆
（`request exceeds the available context size`），要么顺着上下文续写、
把提示词里的 `## Primary Request and Intent` 模板抄一遍。

API 层做了三层防护，你不需要改 harness 配置：

| 防护 | 做法 |
|---|---|
| 寒暄短路 | 末条消息是「你好 / 谢谢 / 你是谁」这类短句且无 `tools` → 丢掉全部上下文，只用人设回一句，约 1 秒 |
| 上下文整形 | 系统提示词压到 3000 字符、历史压到 6000 token，规则加在 system 尾部 |
| 跑偏重答 | 回复命中两条以上摘要模板特征 → 丢掉上下文重答一次 |

带 `tools` 的请求不会被寒暄短路吃掉，工具调用照常返回 `tool_calls`。
细节见 **[docs/API.md](docs/API.md) 的「上下文整形」一节**。

## 本地模型（可选但推荐）

模型在这里只做三件事：理解复杂症状、选择工具、把结果讲成人话。**它不直接执行危险操作**——工具参数由程序校验，L2/L3 需确认。

本机采用 **llama.cpp（llama-server）** 作为模型后端，而不是 Ollama 的调度器：

- `bin\llamacpp\llama-server.exe`（CPU 运行时，45MB，已随项目放好）
- `models\chunxiao-main.gguf`（Qwen2.5-3B-Instruct Q4_K_M，1.8GB，硬链接指向模型 blob，不额外占空间）
- 常驻端口 `127.0.0.1:8721`，走 OpenAI 兼容 `/v1/chat/completions`，`--jinja` 开启原生 tool calling

为什么不用 Ollama 的 serve：这台机器（Intel Arc 核显）上 Ollama 拉起 llama-server 子进程会以 `exit status 5` 立刻失败，而同样参数手动执行完全正常——是 Ollama 调度器的环境问题。直接托管一个常驻进程后，加载和推理都稳定了，顺带还省掉了模型反复加载的等待。

启动 / 查看：
```bat
scripts\start-model.bat          :: 启动（已在跑则复用）
runtime\Scripts\python.exe -m app.core.llamacpp status
runtime\Scripts\python.exe -m app.core.llamacpp stop
```

想换模型：把任意 GGUF 放到 `models\chunxiao-main.gguf`，或改 `config.json` 的 `model.llamacpp_model`。
想回到 Ollama：把 `config.json` 的 `model.runtime` 改成 `"ollama"`，`llm.py` 里两套客户端都保留着。

## 目录结构

```
Chunxiao-flash/
├── app/
│   ├── core/
│   │   ├── config.py      # 配置
│   │   ├── logger.py      # 审计日志
│   │   ├── tools.py       # 工具注册表（分级命令）
│   │   ├── rules.py       # 规则引擎（兜底核心）
│   │   ├── rag.py         # BM25 离线检索
│   │   ├── llm.py         # 模型客户端（llama.cpp / Ollama 双后端，tool calling）
│   │   ├── llamacpp.py    # llama-server 进程托管（启停、健康检查）
│   │   ├── agent.py       # ReAct Agent 引擎
│   │   ├── engine.py      # 巡检编排
│   │   └── daemon.py      # 无人值守守护
│   ├── api/server.py      # OpenAI 兼容 API 服务器
│   ├── mcp_server.py      # MCP 服务（stdio，接入 WorkBuddy 等）
│   ├── cli.py             # 命令行入口
│   ├── desktop.py         # 桌面端（对话窗口）
│   └── main.py            # 统一入口
├── kb/                    # 离线故障处置 SOP
├── bin/llamacpp/          # llama.cpp CPU 运行时
├── models/                # GGUF 本地模型
├── docs/API.md            # OpenAI 兼容 API 接入指南
├── docs/MCP.md            # MCP 接入指南（WorkBuddy / Claude / Cursor）
├── scripts/               # 启动与部署脚本
├── tests/                 # 单元测试
└── config.json
```

## 能处理 / 不能处理

**能处理**：DNS 故障、IP 获取失败、网络服务停止、磁盘临时文件清理、系统文件扫描、Winsock 重置（需确认）、基于事件日志的常见错误诊断。

**不能处理**：硬件物理损坏、开不了机（系统未启动则本程序无法运行）、需要联网下载驱动的场景、复杂第三方软件冲突。

遇到无法处理的情况，系统会明确告知并给出人工建议，不强行修复。

## 测试

```bat
python tests\test_core.py
python tests\test_agent_api.py
```

测试用 mock 隔离了系统命令和模型，验证规则匹配、安全分级、Agent 工具循环、模型降级等核心逻辑。

## 许可证

MIT
