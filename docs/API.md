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

Qoder 的自定义模型（BYOK）保存在 Electron 内部存储里，**只能在界面里添加，不要手改文件**。

路径：设置 → 模型 → 个人模型 → **添加模型**

| 字段 | 填写 |
|---|---|
| Provider | 选「自定义」→ 类型 **OpenAI Compatible** |
| Base URL / API 地址 | `http://127.0.0.1:8000/v1` |
| API Key | `chunxiao`（任意非空即可，本地不校验） |
| 模型 ID | `chunxiao-flash`（或 `chunxiao-flash-fast`） |
| 最大输出 Token | `768`（不要设太大，3B 在 CPU 上跑不动长输出） |
| 上下文窗口 | `4096` |

> 若"添加模型"提示需要管理员开启，说明当前账号归属组织，需组织管理员在后台放开个人模型权限；个人账号一般可直接添加。
>
> 想在 Qoder 里用到春晓的**诊断修复工具**（而不只是当模型聊天），可在项目根目录建 `.mcp.json`，内容见 `docs/MCP.md`。

### dsh（DeepSeek Harness）

dsh 支持自定义 OpenAI 兼容 provider，直接改 `~/.dsh/settings.yaml`（本机已写入，无需重复操作）：

```yaml
llm-pi-ai:
  providers:
    chunxiao-flash-local:
      displayName: 春晓 Flash（本地离线）
      api: openai-completions        # 必需：pi-ai 未内置的路由必须显式声明协议
      baseURL: http://127.0.0.1:8000/v1
      apiKeyEnv: CHUNXIAO_API_KEY
      models:
        - id: chunxiao-flash
          name: Chunxiao Flash（本地 3B）
          contextWindow: 4096
          maxTokens: 768
        - id: chunxiao-flash-fast
          name: Chunxiao Flash（极速）
          contextWindow: 4096
          maxTokens: 512
```

两个容易踩的坑：

1. **`api: openai-completions` 不能省**。`chunxiao-flash-local` 不是 pi-ai 内置 provider，缺这个字段时该路由会被直接跳过——模型选择器里根本看不到。内置路由（如 `openai`、`anthropic`）才可省略。
2. **`apiKeyEnv` 指的不是系统环境变量**，而是 `~/.dsh/.credentials.yaml` 里 `refs` 段的键。所以要在那里放 Key：

```yaml
# ~/.dsh/.credentials.yaml
refs:
  CHUNXIAO_API_KEY: chunxiao-local
```

`setx` 设系统环境变量对已运行的 DSH Desktop 无效（进程启动时快照），改 `refs` 才是 per-request 生效、不用重启的方式。

改完关闭重开模型选择器即可；路由集合变化会自动重新注册适配器，一般无需重启应用。

也可以用环境变量方式走通用 OpenAI 兼容通道：

```bash
export OPENAI_BASE_URL=http://127.0.0.1:8000/v1
export OPENAI_API_KEY=chunxiao
```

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

## 三种工作模式（重要）

`/v1/chat/completions` 分三条路径：

| 模式 | 触发条件 | 行为 | 速度 |
|---|---|---|---|
| **寒暄直答** | 无 `tools`，末条用户消息是短问候/身份问句 | 丢掉 harness 的全部上下文，只用人设直答 | ~1 秒 |
| **直通（默认）** | 其他情况，llama-server 可用 | 上下文整形后转发，`tool_calls` 交给 harness 自己执行 | 3~5 秒 |
| Agent（降级） | 模型服务不可用 | 走内部 Agent：规则引擎 + 知识库 + 内置工具循环 | 视情况 |

> **注意：直通不等于原样转发。** harness 的系统提示词常有上万 token，3B 模型带不动。
> API 在转发前统一做上下文整形，详见下节。

为什么默认直通：harness（dsh / Qoder / WorkBuddy）本来就有自己的工具循环。若我们再跑一遍内部 Agent，等于双份推理，实测慢 10 倍以上（3.3 秒 → 100 秒+），还会重复调用工具。

所以分工是：

- **走 `/v1/chat/completions` = 只把春晓当模型**，工具用 harness 自己的
- **想要春晓的诊断修复工具** → 用 MCP（见 `docs/MCP.md`）或桌面端
- **`/v1/chunxiao/patrol`、`/v1/chunxiao/tools`** → 直接拿到巡检与工具能力

直通模式下 `tools` 是原样透传的，所以 harness 的 function calling 能用。实测：

```
POST /v1/chat/completions
  tools: [get_disk_space]
  "查一下磁盘剩余空间，必须调用 get_disk_space 工具"
→ 2.0s，tool_calls: [{"name":"get_disk_space","arguments":"{\"drive\":\"C\"}"}]
```

## 上下文整形（3B 模型的必需项）

3B 模型 + 8K/16K 上下文，扛不住 harness 那种「系统提示词 + 全量历史 + 压缩摘要」的请求。
不对请求做处理的后果，实测有两种：

```
# 1) 直接撑爆上下文
E srv send_error: request (37625 tokens) exceeds the available context size (8192 tokens)

# 2) 模型被任务上下文带跑，输了「你好」却回一份会话总结
## Primary Request and Intent
用户希望解决网络问题……
## Pending Jobs
```

因此转发前会做四件事（`app/api/server.py: prepare_messages()`）：

1. **寒暄短路**：末条消息是 `你好 / 谢谢 / 你是谁 / 你能做什么` 这类短句且没有 `tools` 时，
   直接丢掉全部上下文，只发「人设 + 这一句」，从根上杜绝续写。~1 秒返回。
2. **系统提示词压缩**：多条 system 合并，超过 3000 字符做头尾保留式压缩（保住身份和尾部规则，中间丢弃）。
3. **历史预算**：从最近往前取，总历史不超过 6000 token，最后一条用户消息无条件保留（过长则截断）。
4. **规则加在 system 尾部**：人设放最前、`【回答规则】`放最后，利用近位效应压掉「复述上下文」倾向。
   带 `tools` 时换成 `【工具规则】`（强调直接调工具），否则 3B 会只说不做、`tool_calls` 返回 null。
5. **跑偏重答**：非流式回复若命中两条以上摘要模板特征，丢掉上下文重答一次。
   命中次数记在 `logs/chunxiao-*.log` 的 `api.degenerate_repaired`。

相关配置（`config.json`）：

| 键 | 默认 | 作用 |
|---|---|---|
| `model.num_ctx` | 16384 | 模型上下文；整形预算以此为上限 |
| `model.max_tokens` | 768 | 回复上限，也参与预算扣减 |

压缩上限与历史预算在 `server.py` 顶部的 `SYSTEM_CHAR_CAP` / `HISTORY_TOKEN_CAP` 里，
CPU 机器上想更快就调小，想要更多上下文就调大（代价是首字延迟线性上升）。

## 工具调用符号说明（仅 Agent 降级模式）

> 直通模式不产生这些符号——回复就是模型原文。下面这段只在模型服务不可用、回退到内部 Agent 时出现。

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
