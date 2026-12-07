# Livis Armor 接入方式

桌面端、CLI、HTTP API 和 Webhook 最终都进入同一套 Event Envelope、规则引擎、任务队列与事件账本。

## 1. 桌面端

桌面端使用原生 WebView 承载 Armor Nexus，不依赖外部浏览器。

```bash
pip install -e '.[desktop]'
livis --config config/example.json desktop
```

可以指定窗口与本地端口：

```bash
livis --config config/example.json desktop --width 1600 --height 1000 --port 8787
```

桌面端与 Web 控制台使用相同的本地 SQLite 账本。

## 2. CLI

```bash
livis --config config/example.json run "检查系统状态" --execute
livis --config config/example.json list
livis --config config/example.json inspect <run_id>
livis --config config/example.json worker
```

## 3. HTTP API

先启动服务：

```bash
livis --config config/example.json ui --host 127.0.0.1 --port 8787
```

### 创建手工任务

```bash
curl -X POST http://127.0.0.1:8787/api/v1/runs \
  -H 'Content-Type: application/json' \
  -d '{"text":"检查系统状态","runner":"echo","externalId":"api-task-001"}'
```

### 提交标准事件

```bash
curl -X POST http://127.0.0.1:8787/api/v1/events \
  -H 'Content-Type: application/json' \
  -d '{
    "source":"monitoring",
    "externalId":"incident-001",
    "type":"incident.opened",
    "occurredAt":"2026-11-12T09:00:00+08:00",
    "subject":{"type":"service","id":"order-service"},
    "data":{"message":"error rate exceeded threshold"}
  }'
```

常用查询接口：

```text
GET /api/v1/health
GET /api/v1/stats
GET /api/v1/runs
GET /api/v1/runs/{run_id}
GET /api/v1/runs/{run_id}/events
GET /api/v1/ledger
GET /api/v1/approvals
```

API只负责接收和查询任务。生产环境应单独运行 Worker：

```bash
livis --config config/example.json worker
```

## 4. Webhook

### 通用 Webhook

```bash
curl -X POST http://127.0.0.1:8787/webhooks/v1/monitoring \
  -H 'Content-Type: application/json' \
  -H 'X-Livis-Event-Id: incident-002' \
  -H 'X-Livis-Event-Type: incident.opened' \
  -d '{"service":"order-service","severity":"critical"}'
```

路径中的 `monitoring` 会成为事件来源。`X-Livis-Event-Id` 用于幂等去重，`X-Livis-Event-Type` 用于匹配规则。

### GitHub Webhook

设置签名密钥并启动服务：

```bash
export LIVIS_GITHUB_WEBHOOK_SECRET='replace-with-a-strong-secret'
livis --config config/example.json ui --host 0.0.0.0 --port 8787
```

在 GitHub Webhook 中配置：

```text
Payload URL: https://your-host/webhooks/v1/github
Content type: application/json
Secret: 与 LIVIS_GITHUB_WEBHOOK_SECRET 相同
```

GitHub 的 `pull_request/opened` 会转换成：

```text
source = github
type = github.pull_request.opened
subject.type = pull_request
```

示例配置中的 `github-pr-opened` 规则会把它分派给 `echo` Runner。正式环境可替换成 Codex Runner。

## 安全建议

- 桌面端和本地 UI 默认只监听 `127.0.0.1`。
- 对公网暴露前应在前面部署 HTTPS 网关和身份认证。
- GitHub Webhook 应始终配置签名密钥。
- Webhook 数据一律标记为 `untrusted`，不直接作为系统指令执行。
- API服务与 Worker 可以分进程部署，共享同一数据库或后续替换成服务端存储。
