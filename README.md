# Livis Armor

通用、确定性、事件驱动的 Agent Automation Harness。Livis Armor 把触发、路由、执行、审批与副作用拆开，让任意语言或模型实现的 Agent 都能通过稳定协议接入。

当前版本已经包含：

- 统一 Event Envelope 与 JSON Runner 协议
- 确定性规则路由、去重、合并键与并发键
- SQLite WAL 事件账本、运行投影与可回放 Trace
- 可领取任务队列、超时、重试、跳数与尝试次数熔断
- 审批 Checkpoint，等待期间不保留进程或模型会话
- Command Runner 插件机制，不绑定任何模型厂商
- `livis` CLI 与明亮 JARVIS 风格的 Armor Nexus 控制台
- 桌面 WebView、HTTP API、通用 Webhook 与 GitHub 签名 Webhook

## 快速开始

要求 Python 3.11+，框架运行时没有第三方依赖。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'

livis --config config/example.json init
livis --config config/example.json run "检查 Harness 状态" --execute
livis --config config/example.json list
```

运行带审批的示例：

```bash
livis --config config/example.json run "执行需要审批的诊断" --execute
livis --config config/example.json list --status waiting_approval
# 从 UI 或 API/CLI 获取 approval_id 后：
livis --config config/example.json approve <approval_id> approved
livis --config config/example.json once
```

启动 Web 控制台：

```bash
livis --config config/example.json ui --port 8787
```

浏览器打开 `http://127.0.0.1:8787`。控制台直接读取本地事件账本，展示 Run 状态、事件流、Runner 网络和待审批操作。

启动桌面端：

```bash
pip install -e '.[desktop]'
livis --config config/example.json desktop
```

HTTP API 与 Webhook 示例参见 [接入方式文档](docs/access-methods.md)。

## 接入任意 Agent

Runner 是一个普通命令：从 `stdin` 读取一个 TaskBundle JSON，在 `stdout` 最后一行输出一个 ActionEnvelope JSON。日志可以写到 `stderr`，也可以在最终 JSON 前输出普通文本。

```json
{
  "runners": {
    "my-agent": {
      "kind": "command",
      "command": ["python3", "path/to/my_agent.py"]
    }
  }
}
```

最小响应：

```json
{
  "protocolVersion": "armor.runner/v1",
  "runId": "run_...",
  "status": "completed",
  "summary": "Task completed",
  "actions": [],
  "artifacts": [],
  "usage": {}
}
```

完整参考实现见 [examples/echo_runner.py](examples/echo_runner.py)，规则配置见 [config/example.json](config/example.json)。

## CLI

```text
livis init                         初始化事件账本
livis emit examples/event.json     接收标准事件
livis run "task" --runner echo    创建手工任务
livis once                         执行一个队列任务
livis worker                       持续消费任务
livis list [--status running]      查询运行投影
livis inspect <run_id>             查看状态与完整事件 Trace
livis why <run_id>                 解释路由和状态演进
livis approve <id> approved        审批并恢复任务
livis cancel <run_id>              取消任务
livis replay <run_id>              回放追加式事件流
livis rules validate               校验并显示规则
livis ui                           启动 Armor Nexus 控制台
```

全局选项 `--data-dir` 默认是 `.livis`，`--config` 默认是 `config/example.json`。

## 架构

```text
Event Source → Event Envelope → Rule Engine → Run Plan → SQLite Queue
                                                       ↓
Event Ledger ← State Machine ← Policy/Approval ← Runner Host → Any Agent
      ↓
Armor Nexus UI / CLI / Replay
```

核心层只做确定性计算与状态迁移；外部命令、模型和工具调用只发生在 Runner 边界。每次迁移都写入事件账本，投影可以查询，Trace 可以回放。

## 项目结构

```text
src/livis_armor/
├── contracts/    # Event、Plan、Task、Action 协议
├── core/         # 规则、状态机、应用服务
├── ledger/       # SQLite 账本、队列、审批与投影
├── plugins/      # Runner 插件边界
├── cli/          # 命令行入口
└── ui/           # Armor Nexus 本地控制台
```

详细设计参见 [新版技术方案](docs/Livis-Armor-Agent-Automation-Harness-技术方案设计.md)。

## 验证

```bash
pytest
ruff check .
```

## License

Apache-2.0
