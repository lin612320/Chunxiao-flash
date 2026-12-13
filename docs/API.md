# Chunxiao-flash API 接入指南

Chunxiao-flash 提供 **OpenAI 兼容 API**，可以像接入 OpenAI 一样接入各种 harness 软件。

## 启动 API 服务

先确保本地模型运行时已启动（llama.cpp，CPU 模式，模型在 D 盘）：
```bat
scripts\start-model.bat
```

再启动 API：
```bat
scripts\start-api.bat
```

> `start-api.bat` 会先自动确保模型就绪，再起 API，所以直接双击它通常也够。
> 模型后端是 llama-server（`127.0.0.1:8721`，OpenAI 兼容 `/v1`），由项目内的 `bin\llamacpp\` 提供，不再依赖 Ollama 的调度器。

默认监听 `http://127.0.0.1:8000`。看到如下输出即成功：

```
Chunxiao-flash API running at http://127.0.0.1:8000
OpenAI-compatible endpoint: http://127.0.0.1:8000/v1
```

自定义端口：
```bat
scripts\cli.bat api --port 9000
```

## 端点一览

| 端点 | 方法 | 说明 |
|------|------|------|
| `/v1/models` | GET | 列出可用模型 |
| `/v1/chat/completions` | POST | 对话（支持 stream） |
| `/v1/chunxiao/tools` | GET | 列出内置工具 |
| `/v1/chunxiao/patrol` | POST | 主动触发一次巡检 |
| `/health` | GET | 健康检查 |

## 可用模型 ID

- `chunxiao-flash` —— 主力（3B）
- `chunxiao-flash-fast` —— 极速（1B）

## 通用配置参数

任何支持 OpenAI 兼容接口的软件，按如下填写：

```
API Base URL:  http://127.0.0.1:8000/v1
API Key:       chunxiao （任意非空字符串即可，本地不校验）
Model:         chunxiao-flash
```

## 各 harness 配置示例

### WorkBuddy

在设置中添加自定义模型提供商（OpenAI Compatible）：
- Base URL：`http://127.0.0.1:8000/v1`
- API Key：`chunxiao`
- 模型：`chunxiao-flash`

### Qoder

设置 → 模型 → 自定义 OpenAI 接口：
- API Base：`http://127.0.0.1:8000/v1`
- Key：`chunxiao`
- 模型 ID：`chunxiao-flash`

### Claude Code / dsh（使用 OpenAI 兼容模式）

设置环境变量：
```bash
export OPENAI_BASE_URL=http://127.0.0.1:8000/v1
export OPENAI_API_KEY=chunxiao
```
或在配置文件中指定 base_url 和模型名。

### 通用 Python 调用

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key="chunxiao",
)
resp = client.chat.completions.create(
    model="chunxiao-flash",
    messages=[{"role": "user", "content": "我连不上网了，帮我看看"}],
)
print(resp.choices[0].message.content)
```

### curl 测试

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"chunxiao-flash","messages":[{"role":"user","content":"检查一下网络"}]}'
```

## 工具调用符号说明

Agent 的工具调用过程会以符号形式嵌入回复正文，任何 harness 都能看到：

| 符号 | 含义 |
|------|------|
| ◉ | 思考过程 |
| ⚙ | 正在调用工具 |
| ✓ | 工具执行成功 |
| ✗ | 工具执行失败 |
| ⚠ | 需要用户确认的高风险操作 |
| ● | 最终回答 |

示例回复：

```
⚙ 调用工具 dns_resolve（READ）
   ✓ DNS 解析: 失败
⚙ 调用工具 flush_dns（L1）
   ✓ DNS 缓存已刷新

---

我已经帮你刷新了 DNS 缓存。刚才检测到域名解析失败，刷新后通常可以恢复。
如果还是无法上网，告诉我具体情况，我继续排查。
```

## 会话隔离

通过 `user` 字段或 `X-Session-Id` 请求头区分不同会话，每个会话有独立的 Agent 历史和授权状态：

```json
{
  "model": "chunxiao-flash",
  "user": "session-001",
  "messages": [...]
}
```

## 主动巡检

```bash
curl -X POST http://127.0.0.1:8000/v1/chunxiao/patrol \
  -H "Content-Type: application/json" \
  -d '{"auto": true}'
```

返回巡检报告 JSON，包含诊断发现、已执行的修复、待确认事项。

## 安全说明

- API 默认只监听 `127.0.0.1`，仅本机可访问，**不要改成 `0.0.0.0` 暴露到网络**
- L1 低风险工具自动执行；L2/L3 需通过桌面端确认
- 所有工具调用都有审计日志，位于 `logs/`
- API Key 不校验，仅用于兼容 OpenAI 客户端格式
