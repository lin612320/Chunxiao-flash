# 接入 MCP 客户端（WorkBuddy / Claude Desktop / Cursor）

Chunxiao-flash 内置一个 **MCP 服务**（stdio，零第三方依赖），把本地诊断与修复能力直接挂进支持 MCP 的客户端。
挂上之后，客户端里的 AI 就能在对话中调用本机工具，实现"它自己动手查、自己动手修"。

> HTTP API（`http://127.0.0.1:8000/v1`）适合把 Chunxiao-flash 当成**模型**用；
> MCP 适合把它当成**工具集**用——两种方式可以同时开。见 [API.md](API.md)。

## 一、WorkBuddy

### 1. 配置

WorkBuddy 读取 `C:\Users\<你的用户名>\.workbuddy\mcp.json`。文件内容：

```json
{
  "mcpServers": {
    "chunxiao-flash": {
      "command": "D:\\Chunxiao-flash\\runtime\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_server"],
      "env": {
        "PYTHONPATH": "D:\\Chunxiao-flash",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

- `command` 用项目自带虚拟环境的 python，避免污染系统环境
- `env.PYTHONPATH` 保证从任意工作目录都能 `-m app.mcp_server`
- 不需要写 `cwd`，服务自身按 `__file__` 定位项目根目录

### 2. 启用

配置写好后**不会自动生效**。打开连接器管理页，在右上角「自定义连接器」入口找到 `chunxiao-flash`，点 **信任 / Trust**。

之后在新对话里让 WorkBuddy 做电脑排查，它会自动调用这些工具。

### 3. 验证

对 WorkBuddy 说：

```
用 chunxiao_status 看一下本地模型和工具状态
```

返回里应能看到 `后端：llamacpp`、`可用工具：14 个`、`知识库片段：17`。

## 二、Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json`：

```json
{
  "mcpServers": {
    "chunxiao-flash": {
      "command": "D:\\Chunxiao-flash\\runtime\\Scripts\\python.exe",
      "args": ["-m", "app.mcp_server"],
      "env": {
        "PYTHONPATH": "D:\\Chunxiao-flash",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8"
      }
    }
  }
}
```

改完重启 Claude Desktop。

## 三、Cursor

`%USERPROFILE%\.cursor\mcp.json`，结构同上。

## 四、暴露的工具

| 工具 | 作用 | 风险 |
|---|---|---|
| `chunxiao_status` | 看模型是否就绪、知识库片段数、工具清单与分级 | READ |
| `chunxiao_patrol` | 全量巡检（网络/DNS/网关/服务/磁盘/事件日志/驱动），`fix=true` 才允许自动修 L1 | 默认只读 |
| `chunxiao_run_tool` | 精确执行单个工具，如 `dns_resolve`、`disk_space`、`event_log` | READ 直接执行 |
| `chunxiao_chat` | 自然语言对话，Agent 自主调工具，返回带符号的调用轨迹 | 内部按级授权 |

返回内容里的符号含义：`◉` 思考 / `⚙` 调用工具 / `✓` 成功 / `✗` 失败 / `⚠` 需确认 / `●` 最终回答。

## 五、安全边界

MCP 通道比桌面端更严格，因为调用方是别的 AI：

- **READ** 级工具（ping、ipconfig、服务状态、磁盘、事件日志、驱动）可直接调用
- **L1** 级修复工具（刷新 DNS、重启白名单服务、清理临时文件、续租 IP）必须显式传 `allow_fix: true` 才执行
- **L2 / L3**（Winsock 重置、SFC、系统还原、注册表、引导修复）在 MCP 通道**一律拒绝**，返回权限错误，只能在桌面端人工确认后执行
- 所有工具调用写入 `logs/chunxiao-*.log` 审计日志

## 六、模型没启动会怎样

MCP 服务第一次被调用 `chunxiao_chat` 时，如果检测到模型没在跑，会**自动拉起 llama-server**（最多等 60 秒）。
拉不起来也不影响使用：直接降级为规则引擎 + 知识库模式，已知故障仍会给出确定的处置结论。

手动控制模型：

```bat
scripts\start-model.bat
runtime\Scripts\python.exe -m app.core.llamacpp status
runtime\Scripts\python.exe -m app.core.llamacpp stop
```

## 七、不开客户端也能自测

服务是纯 stdio 的 JSON-RPC，可以直接喂消息验证：

```bash
printf '%s\n' \
'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}' \
'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"chunxiao_status","arguments":{}}}' \
| runtime/Scripts/python.exe -m app.mcp_server
```

正常应返回两行 JSON：`initialize` 的握手结果和 `chunxiao_status` 的文本内容。
