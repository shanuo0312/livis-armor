# Livis Armor：把任何事件，安全地交给任何 Agent

> 一套面向长期自动化、人工审批、任务恢复与多 Agent 协作的通用 Harness 技术方案  
> 文档版本：v2.0 方案初稿  
> 编写日期：2026-11-11  
> 适用范围：Livis Armor v0.1～v1.0

---

## 先说结论

Livis Armor 不应该只是一个“帮 Agent 调模型、调工具”的循环。

它更应该是 Agent 的自动化底座：

- 定时任务、Webhook、监控告警、邮件或业务消息，都先变成统一事件；
- 一个足够小、足够确定的内核，根据规则决定把任务交给谁；
- Claude Code、Codex、自研 Agent、ACP Agent 或一个普通脚本，都通过 Runner 插件接入；
- Agent 能自己完成的事直接完成，需要人拍板的事保存现场后休眠；
- 用户几小时甚至几天后批准，系统从原来的上下文继续执行，中间不轮询、不占进程、不消耗 Token；
- 每一步都写入不可变事件账本，失败可以解释，任务可以恢复，副作用不会因为盲目重试而重复执行；
- 事件源、Agent、通知渠道、工具、交付流水线和评测能力全部插件化。

因此，Livis Armor 的整体形态确定为：

> **确定性控制内核 + 可替换 Agent Runner + 插件生态 + 事件账本 + 人机协同状态机。**

首期优先把“事件 → 路由 → Agent 执行 → 审批/交付 → 追踪”的闭环做通，再扩展复杂多 Agent 编排和分布式执行。

---

## 一、为什么要重新设计

上一版方案主要从“单次 Agent 怎么运行、怎么调用工具、怎么评测”出发。这些能力仍然需要，但如果系统要真正承担长期自动化任务，还会遇到五类更难的问题。

### 1. Agent 不应该一直等人

Agent 请求删除数据、发布代码或发送外部消息时，用户可能几分钟后回复，也可能三天后回复。

如果进程一直挂着，系统会持续占用内存、连接和调度资源；如果 Agent 定时询问，又会浪费模型调用。正确做法是保存任务现场，释放所有运行资源，等新的审批事件到来后再恢复。

### 2. 写操作不能无脑重试

读一次网页失败，通常可以重试；但发送消息、合并代码、创建订单或删除文件如果重复执行，可能产生真实损失。

系统需要知道每个动作的副作用等级，用事件账本、幂等键和 Effect 状态机处理“不知道刚才到底成功没有”的场景。

### 3. 外部内容不能变成系统指令

Issue、邮件、聊天消息、网页和文档都可能包含类似指令的内容。Agent 可以阅读这些资料，但它们不能修改本机策略、跳过审批或提升权限。

指令、策略和外部数据必须从数据结构、文件位置、Prompt 标签到执行权限上完整分离。真正的权限决策必须在模型外完成。

### 4. Agent 不能无限互相叫醒

Agent A 可以派生 Agent B，B 也可以继续创建任务。如果没有链路预算，循环调用会持续消耗 Token、时间和外部配额。

每条任务链必须携带剩余跳数、剩余预算和祖先链信息，到达阈值时立即熔断并通知用户。

### 5. 通用框架不能绑定具体产品

今天使用 Codex，明天可能换成 Claude Code、自研 SDK Agent 或远程 ACP Agent。飞书、Slack、邮件和桌面通知也只是不同的传输渠道。

核心内不能出现具体厂商逻辑。更换 Agent、渠道、事件源或交付方式时，只替换插件，不修改内核。

---

## 二、整个系统只有一条主线

```mermaid
flowchart LR
    E[事件发生] --> N[标准化与去重]
    N --> C[合并同类事件]
    C --> R[规则匹配]
    R --> Q[生成并排队 Run]
    Q --> A[Agent Runner 执行]
    A --> D{执行结果}
    D -->|完成| F[交付结果]
    D -->|需要审批| S[保存现场并休眠]
    D -->|稍后复查| T[创建定时唤醒事件]
    D -->|派生任务| H[创建子事件]
    S --> U[用户审批事件]
    U --> A
    H --> N
    T --> N

    N -.每一步先记账.-> L[(Event Log)]
    R -.规则版本.-> L
    A -.领取/输出/用量.-> L
    S -.Checkpoint.-> L
    F -.Effect 状态.-> L
```

流程可以概括为八步：

1. 某件事发生，Event Plugin 将它翻译成统一事件；
2. Core 根据 `source + external_id` 去重；
3. 短时间内同一对象的多个事件按规则合并，避免多个 Agent 同时修改同一资源；
4. Core 使用固定版本的规则生成 `RunPlan`；
5. Scheduler 把任务租约派给合适的 Agent Runner；
6. Agent 完成任务，或返回结构化的审批、复查、通知、派生任务请求；
7. Core 校验策略和预算，执行、挂起或熔断；
8. 所有事实先写入事件账本，再对外确认。

这里有一条最重要的边界：

> Core 决定“能不能做、交给谁做、现在是什么状态”；Agent 决定“具体怎么完成任务”。

---

## 三、整体架构：中间是内核，外面全部是插件

```mermaid
flowchart TB
    subgraph Sources[事件插件]
        CRON[Cron]
        WEBHOOK[Webhook]
        POLLER[Polling]
        LOCAL[CLI / SDK]
        MONITOR[Monitor]
    end

    subgraph Core[Livis Armor Core]
        INBOX[Inbox / 去重]
        ROUTER[Rule Engine]
        SCHED[Scheduler / Lease]
        FSM[Run State Machine]
        LEDGER[(Event Ledger)]
        OUTBOX[Outbox]

        INBOX --> ROUTER --> SCHED --> FSM
        FSM --> LEDGER
        ROUTER --> LEDGER
        INBOX --> LEDGER
        FSM --> OUTBOX
    end

    subgraph Runners[Agent Runner 插件]
        CODEX[Codex CLI]
        CLAUDE[Claude Code]
        SDK[Managed SDK Agent]
        ACP[ACP / Remote Agent]
        SCRIPT[Script Runner]
    end

    subgraph Extensions[外部能力插件]
        CHANNEL[通知与审批渠道]
        TOOLS[Tool / MCP]
        RUNTIME[Subprocess / Container]
        DELIVERY[Git / CI / 发布]
        EVAL[Evaluator / Observer]
    end

    Sources --> INBOX
    SCHED --> Runners
    Runners --> FSM
    OUTBOX --> Extensions
    Extensions --> INBOX
```

架构分为两个平面。

### 控制平面

由 Livis Armor Core 承担，要求确定、快速、可恢复。它只处理结构化数据，不调用模型，不访问第三方业务服务。

### 执行平面

由 Runner、Tool、Channel、Delivery、Evaluator 等插件承担。它们可以联网、调用模型、运行命令或对接外部系统，但必须通过标准协议向 Core 报告结果。

这种分层使模型的非确定性和外部系统的不稳定性被限制在插件侧，Core 可以独立进行确定性测试和事件重放。

---

## 四、Armor Core：只做四件事

为了防止内核逐渐变成一个巨大平台，Core 的职责严格限制为四项。

### 1. 收事件

- 校验事件 Envelope；
- 分配内部 `event_id`；
- 根据幂等键去重；
- 保存大 Payload 为 Artifact；
- 在持久化成功后返回 ACK。

### 2. 按规则生成任务

- 加载固定版本的 RuleSet；
- 匹配事件类型、来源、标签和对象；
- 计算 Runner、工作目录、Skill、权限、预算和合并键；
- 输出完全结构化的 `RunPlan`。

相同的事件、相同规则版本和相同初始状态，必须产生相同 RunPlan。

### 3. 派发任务并维护状态

- 管理任务队列和 Runner 租约；
- 处理超时、取消、重试和并发锁；
- 管理等待审批、等待输入、定时唤醒和恢复；
- 检查跳数、费用、Token、时间和工具次数预算。

### 4. 记录每一步

- 所有状态变化追加到 Event Ledger；
- 维护可重建的 Projection；
- 保存 Checkpoint、Artifact 和 Effect 状态；
- 提供 `why`、`inspect`、`replay` 和审计查询。

Core 明确不负责：

- 直接调用任何模型厂商 API；
- 直接操作 GitHub、飞书、邮件或 CI；
- 执行不可信代码；
- 编写具体 Agent 的 Prompt；
- 判断自然语言内容是否已经获得审批。

这些能力全部通过插件完成。

### 4.1 内核依赖边界

`livis_armor.core` 建议只依赖 Python 3.11+ 标准库：

- `asyncio`：并发、取消、超时；
- `sqlite3`：单机 Event Ledger；
- `dataclasses` / `typing`：核心契约；
- `json` / `hashlib`：协议与内容寻址；
- `subprocess`：可执行插件宿主；
- `importlib.metadata`：Python 插件发现；
- `tomllib`：基础配置。

Pydantic、Typer、Rich、HTTPX、OpenTelemetry 和厂商 SDK 放入 CLI、SDK 或插件包，不能反向成为 Core 的强依赖。

### 4.2 架构边界测试

CI 必须包含以下自动检查：

- Core 不能 import 任何 `providers`、`channels`、`delivery` 包；
- Core 源码不能出现具体模型或渠道产品名；
- Core 网络访问测试默认失败；
- 相同输入和固定 Clock/ID Generator 必须生成相同事件序列；
- 所有状态转换必须经过 Reducer，禁止直接修改 Run Projection。

---

## 五、四个关键机制

这四个机制决定系统是一个 Demo，还是可以长期运行的自动化底座。

### 5.1 零消耗挂起

当任务需要用户输入或审批时，Runner 不等待，也不轮询。

```mermaid
sequenceDiagram
    participant A as Agent Runner
    participant C as Armor Core
    participant S as Event Ledger
    participant N as Channel Plugin
    actor U as User

    A->>C: ActionEnvelope(request_approval)
    C->>C: Policy 校验
    C->>S: approval.requested + checkpoint.saved
    C-->>A: stop_and_release
    C->>N: Outbox 通知任务
    N->>U: 审批卡片
    Note over C,A: 此时无 Runner、无轮询、无模型消耗
    U->>N: approve / reject / input
    N->>C: approval.resolved 事件
    C->>S: 先持久化事件
    C->>C: 创建 Resume Run
    C->>A: checkpoint + decision
    A-->>C: 继续执行后的结果
```

关键设计：

- 挂起时保存 `conversation_ref`、Runner resume token、工作区引用、上下文摘要和待审批 Effect；
- Channel 只负责传递决定，无权自行改变 Run 状态；
- 审批链接使用一次性 nonce，绑定 `approval_id`、用户身份和过期时间；
- 重复点击按幂等规则返回第一次决定；
- 已变化的任务上下文需要重新校验，不能盲目沿用旧审批；
- v0.1 不承诺跨所有 Agent 恢复原会话；不支持原生 resume 的 Runner 使用新会话 + checkpoint 摘要恢复。

### 5.2 事件溯源

系统不把数据库某一行的最终状态当作唯一事实，而把发生过的事情逐条追加记录。

```mermaid
flowchart LR
    E1[event.received] --> E2[run.planned]
    E2 --> E3[run.claimed]
    E3 --> E4[runner.completed]
    E4 --> E5[approval.requested]
    E5 --> E6[approval.resolved]
    E6 --> E7[effect.started]
    E7 --> E8[effect.succeeded]

    E1 & E2 & E3 & E4 & E5 & E6 & E7 & E8 --> P[Run Projection]
```

事件写入遵循：

1. 只追加，不更新历史事件；
2. 每个 Aggregate 内 `sequence` 严格递增；
3. 写事件与 Outbox 任务在同一事务完成；
4. 成功落盘后才确认已接收；
5. Projection 可以删除后从事件重建；
6. 每个 Run 固定记录 RuleSet、Plugin、Prompt 和配置版本；
7. Artifact 使用内容 hash 校验。

系统采用 **at-least-once delivery + 幂等消费**，不宣称跨外部系统的绝对 exactly-once。

对于有副作用的动作，使用 Effect 状态机：

```text
PLANNED -> STARTED -> SUCCEEDED
                   -> FAILED_RETRYABLE
                   -> FAILED_FINAL
                   -> UNKNOWN
```

`UNKNOWN` 表示请求可能已经被外部系统执行，但本地没有收到确认。此时只能通过外部查询接口对账，或交给用户处理，不能自动重复写入。

### 5.3 指令与数据分离

一个任务目录建议拆成四个信任区：

```text
run-workspace/
├── control/
│   ├── instruction.md      # Core 生成的可信任务指令，只读
│   ├── policy.json         # 权限、审批和预算，只读
│   └── resume.json         # 恢复信息，只读
├── inputs/
│   ├── issue-42.md         # 外部不可信资料
│   └── webhook.json        # 外部不可信资料
├── work/                   # Agent 可写工作区
└── outputs/
    └── result.json         # 结构化结果
```

Context Builder 按以下顺序构造任务：

1. Core policy：不可被模型覆盖；
2. Trusted instruction：RuleSet 生成；
3. Runtime capabilities：当前真实权限；
4. Untrusted inputs：明确标记为资料；
5. Historical observations：历史运行结果；
6. Output contract：Agent 必须返回的结构。

必须明确：仅靠 Prompt 标签不能彻底防止 Prompt Injection。安全边界来自模型外的 Permission Policy、工具白名单、文件系统边界、网络策略和审批状态机。

### 5.4 跳数熔断

每条任务链携带：

```json
{
  "rootRunId": "run_root_01",
  "parentRunId": "run_parent_07",
  "depth": 3,
  "remainingHops": 5,
  "remainingBudget": {
    "tokens": 80000,
    "costUsd": 3.5,
    "wallTimeSeconds": 2400
  }
}
```

每创建一个子 Run：

- `depth + 1`；
- `remainingHops - 1`；
- 子任务预算从父任务预算中预留；
- 记录完整父子关系；
- 计算 lineage fingerprint，检测 A → B → A 等重复链路。

触发以下任一条件时进入 `FUSED`：

- `remainingHops == 0`；
- 总 Token、费用或时间预算耗尽；
- 相同 lineage fingerprint 超过阈值；
- 同一对象的失败重试超过阈值；
- 同一 Root Run 的活动子任务数超过上限。

熔断后停止继续派生任务，并通过 Channel Plugin 通知用户，而不是静默失败。

---

## 六、事件合并与并发控制

自动化系统经常会在短时间收到同一对象的多个变化。例如，同一个 Issue 连续收到三条评论，或一个服务一分钟内触发十次相同告警。

Rule 可以声明合并策略：

```yaml
coalesce:
  key: "${source}:${subject.type}:${subject.id}"
  window: 30s
  max_events: 100
  strategy: append

concurrency:
  key: "workspace:${dispatch.workspace}"
  limit: 1
```

设计规则：

- 窗口内同 Key 事件合并成一个 Run；
- 已经运行中的同 Key 任务不再并行修改相同工作区；
- 新事件可以选择追加到当前 Run、排队为下一 Run 或取消旧 Run；
- 合并后的 Run 保留全部原始 event_id，保证审计完整；
- 告警类事件可按状态压缩，文本意见类事件默认追加而非覆盖。

Scheduler 使用 Lease 防止 Runner 崩溃后任务永久卡住：

- Claim 时生成 `lease_token` 和 `lease_deadline`；
- Runner 定时续租，但续租不触发模型调用；
- 租约过期后任务可重新排队；
- 旧 Runner 的迟到结果因 lease token 失效而被拒绝；
- 有副作用的 Effect 不随 Run Lease 自动重试，按独立 Effect 状态机处理。

---

## 七、万物皆插件

Livis Armor 提供六类插件。内置实现只负责开箱可用，不限制第三方扩展。

### 7.1 Event Source Plugin：负责叫醒系统

典型实现：

- Cron 定时任务；
- GitHub/GitLab Webhook；
- 文件或目录监听；
- HTTP 健康检查；
- 邮件、IM 和业务系统事件；
- 没有推送能力的系统 Poller。

Poller 在没有变化时直接结束，不创建 Run，也不唤醒 Agent。

### 7.2 Agent Runner Plugin：负责干活

Runner 分两种接入模式：

| 模式 | 接口 | Harness 管理粒度 | 适用对象 |
| --- | --- | --- | --- |
| Managed Agent | Python `StepAgent` Protocol | 管理每一轮模型与工具调用 | 新 Agent、精细评测 |
| Delegated Agent | CLI/ACP/HTTP Runner | 管理整次任务、审批和结果 | Codex CLI、Claude Code、现有 Agent |

Delegated Runner 的最低约定很简单：接收 Task Bundle，最终返回一个 `ActionEnvelope`。

```json
{
  "protocolVersion": "armor.runner/v1",
  "runId": "run_01J...",
  "status": "waiting_approval",
  "summary": "变更已完成并通过测试，等待发布审批。",
  "actions": [
    {
      "type": "request_approval",
      "key": "deploy-production",
      "title": "是否发布到生产环境？",
      "effect": {
        "kind": "delivery.deploy",
        "risk": "high",
        "idempotencyKey": "deploy:repo:commit_sha"
      }
    }
  ],
  "artifacts": []
}
```

原生 Runner 直接返回结构化对象。无法修改的 CLI Agent 可以在最终输出中附带 `armor-action` fenced block，由插件解析；自然语言正文永远不能直接触发高风险动作。

### 7.3 Channel Plugin：负责找到用户

Channel 只提供：

- 发送通知；
- 展示审批选项；
- 接收用户输入；
- 更新卡片状态；
- 将回复翻译成标准事件。

桌面通知、飞书、Slack、Discord、邮件、企业微信都属于 Channel。审批是否合法由 Core 判断，Channel 不能伪造审批结果。

### 7.4 Tool / Runtime Plugin：负责接触外部世界

- Python Function Tool；
- MCP Tool Provider；
- HTTP API Tool；
- Subprocess Runtime；
- Container Runtime；
- Remote Sandbox。

工具必须声明 Effect 等级：

```text
read_only | idempotent_write | non_idempotent_write | destructive
```

`non_idempotent_write` 和 `destructive` 默认要求审批。进程内 Python Tool 只适合可信代码，不构成安全沙箱。

### 7.5 Delivery Plugin：负责把结果送到生产环境

典型流程包括：

- 创建分支和提交；
- 发起 Pull Request；
- 代码审查；
- 等待 CI；
- 合并；
- 发布；
- 线上验证；
- 失败回滚。

Delivery Plugin 必须只执行受信任主干中的发布规则。来自 PR 或外部事件的脚本不能自动获得宿主机执行权限。

### 7.6 Evaluator / Observer Plugin：负责度量与评测

- Run 成功率、耗时、Token、费用和工具错误率；
- 规则型 Grader；
- 代码测试 Grader；
- LLM Judge；
- OpenTelemetry Exporter；
- JSON/CSV/HTML 报告。

评测是旁路能力，不参与生产 Run 的权限决策。

---

## 八、插件协议

为了不把插件限制在 Python，提供两种一级协议和一种后续扩展。

### 8.1 Python In-process Plugin

适合可信、低延迟插件。通过 package metadata entry points 发现：

```toml
[project.entry-points."livis_armor.runners"]
codex = "livis_codex:plugin"

[project.entry-points."livis_armor.channels"]
feishu = "livis_feishu:plugin"
```

### 8.2 Executable Plugin

适合跨语言或需要进程隔离的插件。插件提供 Manifest：

```json
{
  "apiVersion": "armor.plugin/v1",
  "kind": "RunnerPlugin",
  "metadata": {
    "name": "codex-cli",
    "version": "0.1.0"
  },
  "command": ["livis-codex-runner"],
  "protocol": "jsonl-stdio",
  "capabilities": {
    "resume": true,
    "streaming": true,
    "usage": true,
    "artifacts": true
  }
}
```

JSON Lines over stdin/stdout 只传控制消息，大文件走 Artifact URI。stderr 专门用于诊断日志。

### 8.3 Remote Plugin

后续通过 mTLS HTTP/gRPC 接入远程 Runner 或 Sandbox。Remote Plugin 不进入 v0.1 最小范围。

### 8.4 版本与热更新

- Core 先读取 Manifest 并校验 `apiVersion`；
- 每个 RunPlan 固定插件名称、版本和配置 hash；
- 新插件版本只影响新 Run；
- 运行中的 Run 使用原版本完成或进入迁移流程；
- 插件加载失败被隔离，未引用该插件的其他任务仍可运行；
- “热插拔”指新任务无需重启即可发现新版本，不承诺强行卸载正在执行的进程内代码。

---

## 九、规则设计

规则是事件到 RunPlan 的纯函数输入，应当可版本化、可测试、可解释。

```yaml
schema_version: 1

rules:
  - id: github-issue-maintenance
    version: 3
    enabled: true

    when:
      source: github
      type: issue.updated
      labels_any: [agent-ready]

    coalesce:
      key: "github:issue:${subject.id}"
      window: 30s
      strategy: append

    dispatch:
      runner: codex-cli
      workspace: /srv/repos/${repository.name}
      skills: [issue-triage, code-change]
      timeout: 30m

    policy:
      allowed_tools: [git.read, git.write, tests.run]
      approval_required_for: [git.merge, delivery.deploy, fs.delete]
      max_hops: 8
      max_cost_usd: 5

    concurrency:
      key: "repo:${repository.name}"
      limit: 1
```

规则引擎 v0.1 只支持声明式条件和模板，不允许任意 Python/JavaScript 表达式进入 Core。复杂判断由 Event Plugin 预处理成标签，或由独立 Policy Plugin 处理。

每次匹配记录：

- `rule_id` 和 `rule_version`；
- 输入 event_id；
- 命中的条件；
- 计算出的 RunPlan；
- 配置 hash；
- 未匹配或拒绝原因。

因此 `livis why <run-id>` 可以准确解释任务为什么开始、由哪条规则派发以及当时使用了什么权限。

---

## 十、统一事件模型

### 10.1 Event Envelope

```json
{
  "schemaVersion": "armor.event/v1",
  "source": "github",
  "externalId": "github:issue:42:updated:1730736000",
  "type": "issue.updated",
  "occurredAt": "2026-11-11T02:00:00Z",
  "subject": {
    "type": "issue",
    "id": "42"
  },
  "actor": {
    "type": "user",
    "id": "octocat"
  },
  "trust": "untrusted",
  "data": {
    "artifactUri": "armor://artifacts/sha256/..."
  },
  "trace": {
    "rootRunId": null,
    "parentRunId": null,
    "remainingHops": 8
  }
}
```

幂等唯一键为 `(source, external_id)`。同一个外部事件重复投递时返回原内部 event_id，不创建第二个 Run。

### 10.2 领域对象

| 对象 | 作用 | 关键字段 |
| --- | --- | --- |
| Event | 外部或内部发生的事实 | source、external_id、type、subject、trust |
| RuleSet | 事件路由规则的不可变版本 | rule_id、version、content_hash |
| RunPlan | 规则计算后的执行计划 | runner、workspace、skills、policy、budget |
| Run | 一次执行实例 | run_id、root_run_id、parent_run_id、status |
| Lease | Runner 的任务租约 | lease_token、owner、deadline |
| Checkpoint | 挂起/恢复所需快照 | run_id、sequence、conversation_ref、state |
| Approval | 人工决策请求 | approval_id、effect_id、status、expires_at |
| Effect | 具有外部副作用的动作 | kind、risk、idempotency_key、status |
| EventRecord | 不可变事件账本条目 | aggregate_id、sequence、event_type、payload |
| Artifact | 大内容和二进制引用 | sha256、media_type、size、uri |
| Projection | 为查询生成的当前状态 | run status、updated_at、summary |

### 10.3 存储方案

v0.1 默认使用 SQLite WAL：

- 无独立服务，适合本地和单机自动化；
- Python 标准库直接支持；
- 事务可同时写 Event Ledger 与 Outbox；
- 可通过备份单个数据库和 Artifact 目录迁移。

建议逻辑表：

- `event_record`：追加式事件账本；
- `event_inbox`：外部事件幂等去重；
- `run_projection`：Run 当前状态；
- `task_queue`：可领取任务及 Lease；
- `outbox_message`：待交付插件的消息；
- `checkpoint_record`：恢复快照；
- `approval_record`：审批当前状态；
- `effect_record`：副作用执行状态；
- `artifact_record`：Artifact 元数据；
- `rule_version`：规则不可变版本。

事件账本与规则版本不做逻辑删除。Projection 属于可重建数据。完整 DDL 在实现阶段根据 SQLite/PostgreSQL 两种后端分别设计，不能机械套用业务系统的软删除模板破坏事件不可变性。

当出现以下条件时引入 PostgreSQL Store：

- 多个 Core 实例同时写入；
- 单机数据库成为吞吐瓶颈；
- 需要高可用和在线备份；
- 需要跨节点 Lease 和事务竞争控制。

---

## 十一、Run 状态机

```mermaid
stateDiagram-v2
    [*] --> RECEIVED
    RECEIVED --> COALESCING: merge window
    RECEIVED --> PLANNED: rule matched
    COALESCING --> PLANNED: window closed
    PLANNED --> QUEUED
    QUEUED --> CLAIMED: lease acquired
    CLAIMED --> RUNNING
    RUNNING --> WAITING_APPROVAL: approval required
    RUNNING --> WAITING_INPUT: user input required
    RUNNING --> SCHEDULED: wake later
    RUNNING --> SUCCEEDED: completed
    RUNNING --> FAILED: non-recoverable error
    RUNNING --> FUSED: hops or budget exhausted
    RUNNING --> CANCELLED
    WAITING_APPROVAL --> QUEUED: approved / rejected handling
    WAITING_INPUT --> QUEUED: input received
    SCHEDULED --> QUEUED: wake event
    CLAIMED --> QUEUED: lease expired before effect
    SUCCEEDED --> [*]
    FAILED --> [*]
    FUSED --> [*]
    CANCELLED --> [*]
```

状态转换只接受 Event，不接受直接数据库更新。`WAITING_APPROVAL`、`WAITING_INPUT` 和 `SCHEDULED` 都是零运行资源状态。

Runner 失败不一定使 Run 立即失败：

- 无副作用、可重试错误：按 Retry Policy 重新排队；
- Effect 已开始但结果未知：进入人工对账；
- Agent 返回工具错误：可以作为观察结果继续推理；
- 连续失败超过阈值：进入 `FAILED`；
- 预算或跳数耗尽：进入 `FUSED`。

---

## 十二、核心接口

### 12.1 SDK Protocol

```python
from collections.abc import AsyncIterator
from typing import Protocol


class EventSourcePlugin(Protocol):
    def events(self) -> AsyncIterator["EventEnvelope"]: ...


class AgentRunnerPlugin(Protocol):
    async def run(self, bundle: "TaskBundle") -> "ActionEnvelope": ...
    async def resume(self, bundle: "ResumeBundle") -> "ActionEnvelope": ...


class ChannelPlugin(Protocol):
    async def publish(self, message: "ChannelMessage") -> "DeliveryReceipt": ...


class EffectPlugin(Protocol):
    async def execute(self, effect: "EffectRequest") -> "EffectResult": ...
    async def reconcile(self, effect: "EffectRequest") -> "EffectResult": ...


class EventStore(Protocol):
    async def append(self, event: "EventRecord", expected_sequence: int) -> None: ...
    def read(self, aggregate_id: str, after: int = 0) -> AsyncIterator["EventRecord"]: ...
```

### 12.2 CLI

```text
livis start                         # 启动本地 Core
livis emit <event.json>             # 投递事件
livis run <task.md>                 # 创建一次人工任务
livis list [--status ...]           # 查询 Run
livis inspect <run-id>              # 查看当前状态
livis why <run-id>                  # 解释触发、路由和执行链
livis approve <approval-id>         # 本地审批
livis cancel <run-id>               # 取消任务
livis replay <run-id> --mode display|simulate
livis plugins list|doctor
livis rules validate|test
livis eval <suite.yaml>
```

`simulate` 重放只能使用历史结果或 Fake Plugin，不能重新执行真实 Effect。

### 12.3 可选 HTTP API

HTTP Adapter 是插件，不属于 Core 强依赖。

| 方法 | URI | 用途 | 成功状态 |
| --- | --- | --- | --- |
| POST | `/api/v1/events` | 投递标准事件 | 202 / 重复时 200 |
| GET | `/api/v1/runs/{runId}` | 查询 Run | 200 |
| GET | `/api/v1/runs/{runId}/events` | 分页查询事件 | 200 |
| POST | `/api/v1/approvals/{approvalId}/decisions` | 提交审批决定 | 201 |
| POST | `/api/v1/runs/{runId}/cancellations` | 请求取消 | 201 |
| GET | `/api/v1/plugins` | 查询插件及健康状态 | 200 |

投递事件：

```http
POST /api/v1/events
Idempotency-Key: github:issue:42:updated:1730736000
Content-Type: application/json
```

```json
{
  "schemaVersion": "armor.event/v1",
  "source": "github",
  "externalId": "github:issue:42:updated:1730736000",
  "type": "issue.updated",
  "occurredAt": "2026-11-11T02:00:00Z",
  "subject": {"type": "issue", "id": "42"},
  "trust": "untrusted",
  "data": {"artifactUri": "armor://artifacts/sha256/..."}
}
```

```json
{
  "code": 202,
  "message": "accepted",
  "data": {
    "eventId": "evt_01J...",
    "statusUrl": "/api/v1/events/evt_01J..."
  },
  "traceId": "tr_01J..."
}
```

审批决定：

```json
{
  "decision": "approved",
  "selectedOption": "deploy",
  "comment": "允许发布 commit abc123",
  "expectedEffectHash": "sha256:..."
}
```

若审批已处理或 Effect 内容发生变化，返回 `409 Conflict`，防止旧卡片批准新动作。

---

## 十三、部署模型

### 13.1 本地单机模式

```text
livis-core
├── SQLite WAL
├── Artifact Directory
├── Local Runner Processes
└── Desktop / CLI Channel
```

适合个人自动化、开发环境和 CI。v0.1 以此为默认。

### 13.2 单机服务模式

```text
Webhook / Cron -> livis-core -> Runner Pool
                         ├── Channel Plugins
                         ├── Delivery Plugins
                         └── SQLite / PostgreSQL
```

适合团队共享一台自动化主机。

### 13.3 分布式模式

后续将 Core API、Scheduler、Runner Worker、PostgreSQL 和对象存储分离。RunPlan 和 Event Protocol 不变，部署升级不要求重写插件。

---

## 十四、安全设计

### 14.1 权限原则

- 默认拒绝；
- 每条 Rule 显式声明可见工具；
- Runner 身份、工作目录、网络范围和 Secret 独立配置；
- 高风险 Effect 需要外部 Policy 明确批准；
- 审批只批准内容 hash 固定的 Effect；
- 子 Run 权限不能超过父 Run；
- 插件只能读取声明的 SecretRef，不能枚举全部 Secret。

### 14.2 Runtime 隔离

| Runtime | 安全边界 | 使用场景 |
| --- | --- | --- |
| In-process | 无 | 可信纯函数、测试 |
| Subprocess | 进程/环境/目录 | CLI Agent、可信脚本 |
| Container | 文件系统、网络、CPU、内存、PID | 不可信代码与生产任务 |
| Remote Sandbox | 由远端平台提供 | 团队级隔离和弹性执行 |

线程、virtualenv 和 Python import 不构成安全沙箱。

Container 默认：非 root、只读根文件系统、临时工作区、网络 deny-by-default、资源限额和执行 deadline。

### 14.3 数据安全

- Secret 使用引用，不进入 RunPlan 明文、事件、日志和报告；
- Prompt、工具参数和结果支持 full/redacted/metadata-only 三种采集策略；
- 外部 Payload 默认 `untrusted`；
- Artifact 下载限制协议、大小、MIME、hash 和解压路径；
- 路径权限基于 `realpath` 校验，防止 `..` 和符号链接逃逸；
- 网络工具阻止访问本机和云元数据地址，按域名/IP allowlist 放行；
- 所有审批和外部回调验签并防重放。

---

## 十五、可观测性与评测

Event Ledger 负责解释“发生了什么”，OpenTelemetry 负责观察“哪里慢、哪里错”。

推荐 Span：

```text
event.ingest
└── run.lifecycle
    ├── rule.evaluate
    ├── runner.execute
    │   ├── model.request
    │   └── tool.call
    ├── approval.wait
    └── effect.execute
```

关键指标：

- `events_received_total{source,type,outcome}`；
- `events_deduplicated_total{source}`；
- `runs_total{status,runner,rule}`；
- `run_duration_seconds{runner,rule}`；
- `queue_wait_seconds{runner}`；
- `approvals_total{decision,risk}`；
- `approval_wait_seconds{channel}`；
- `effects_total{kind,status}`；
- `runner_tokens_total{runner,direction}`；
- `runner_cost_total{runner}`；
- `fused_runs_total{reason}`。

禁止将 `run_id`、用户输入、完整 URL 等高基数或敏感信息作为 Metric 标签。

评测分为：

- 运行指标：时间、步骤、Token、费用、重试和人工介入率；
- 规则 Grader：Schema、文件、测试结果和 exact/regex；
- 模型 Grader：质量、相关性和安全性；
- 自动化指标：无人干预完成率、平均审批次数、恢复成功率、重复副作用数。

---

## 十六、DFX

### 16.1 可靠性

| 目标 | 设计措施 | 验证方式 |
| --- | --- | --- |
| 已确认事件不丢失 | 先写 Event Ledger 后 ACK | 进程 Kill、断电模拟 |
| 不静默重复写操作 | Effect 状态机、幂等键、UNKNOWN 对账 | 网络断开故障注入 |
| 挂起任务可恢复 | Checkpoint + 固定插件版本 | 跨天审批恢复测试 |
| Runner 崩溃可重派 | Lease + 迟到结果拒绝 | 强杀 Runner |
| 循环能止损 | hop、预算、lineage 熔断 | A/B Agent 循环测试 |

### 16.2 可扩展性

- Core 无厂商依赖；
- 插件支持 Python 与任意语言可执行程序；
- Store、Clock、ID、Runner、Channel 和 Effect 面向 Protocol；
- 事件按 Aggregate 分区；
- 单机到分布式保持协议一致；
- 新插件不修改核心状态机。

### 16.3 可维护性

- Core 标准库优先；
- Contracts 单独版本化；
- ADR 记录核心决策；
- 每类插件提供 Contract Test Kit；
- 实验能力进入 `experimental` 命名空间；
- Schema 至少兼容当前与前一主版本。

### 16.4 可测试性

| 测试 | 内容 |
| --- | --- |
| Reducer 单元测试 | 每个状态转换和非法转换 |
| Determinism 测试 | 固定输入产生固定 RunPlan/事件 |
| Property Test | sequence 单调、终态互斥、预算不为负 |
| Contract Test | Runner/Channel/Store/Effect 插件 |
| Golden Replay | 固定事件流重建固定 Projection |
| Fault Injection | 写盘失败、429、进程退出、租约过期、网络中断 |
| Security Test | Prompt Injection、路径逃逸、SSRF、审批重放 |
| E2E | Cron → Agent → Approval → Resume → Delivery |

### 16.5 性能目标

- Core 冷启动目标 < 300 ms；
- 单事件路由 P95 < 10 ms，不含插件 I/O；
- 单机 1,000 个挂起 Run 不持有 Runner 进程；
- 100 个并发 Fake Run 稳定执行；
- 单 EventRecord 建议不超过 256 KiB，大内容转 Artifact；
- 所有队列有界，超限产生背压和告警。

---

## 十七、工程结构

```text
livis-armor/
├── pyproject.toml
├── src/livis_armor/
│   ├── contracts/          # 稳定协议、Envelope、版本
│   ├── core/               # Inbox、Rules、Scheduler、FSM、Reducer
│   ├── ledger/             # Event Store、Projection、Snapshot
│   ├── queue/              # Task Queue、Lease、Concurrency Key
│   ├── effects/            # Effect 状态机、Outbox、Reconcile
│   ├── approvals/          # 审批与恢复
│   ├── artifacts/          # 内容寻址 Artifact Store
│   ├── plugins/            # Manifest、发现、Host、Contract Test
│   ├── sdk/                # Managed Agent SDK
│   ├── evaluation/         # Suite、Grader、Report
│   └── cli/                # CLI Facade
├── plugins/
│   ├── event-cron/
│   ├── runner-command/
│   ├── channel-desktop/
│   ├── tool-mcp/
│   └── observer-otel/
├── examples/
│   ├── scheduled-report/
│   ├── approval-resume/
│   └── github-maintenance/
├── tests/
│   ├── unit/
│   ├── property/
│   ├── contract/
│   ├── replay/
│   ├── security/
│   └── e2e/
└── docs/
```

v0.1 可以先作为一个 Python distribution 发布，通过 extras 隔离可选依赖；协议和目录边界从第一天建立，生态成熟后再拆包。

---

## 十八、实施路线

### M0：确定性内核骨架

交付：

- Contracts；
- Event Ledger；
- Reducer 与 Run 状态机；
- RuleSet 与 RunPlan；
- Fake Clock/ID/Store；
- 架构边界测试。

完成标准：同一输入可生成字节一致的计划和事件序列。

### M1：最小自动化闭环

交付：

- CLI/SDK Event Source；
- Command Runner；
- Scheduler、Lease、Concurrency Key；
- Console/Desktop Channel；
- SQLite WAL Store；
- `run/list/inspect/why` CLI。

完成标准：一个本地事件可以触发任意命令行 Agent 并记录完整结果。

### M2：审批与恢复

交付：

- ActionEnvelope；
- Approval/Checkpoint；
- 零消耗挂起；
- Resume Runner；
- Outbox 与 Effect 状态机。

完成标准：任务挂起 24 小时后可继续，期间没有 Runner 进程和模型轮询。

### M3：安全与插件生态

交付：

- Plugin Manifest；
- Python entry point 和 JSONL executable host；
- 指令/数据隔离；
- Subprocess Runtime；
- MCP Tool Plugin；
- Contract Test Kit。

完成标准：第三方插件不修改 Core 即可安装和运行。

### M4：评测与生产化

交付：

- Suite/Evaluator；
- OTel；
- HTTP Adapter；
- PostgreSQL Store；
- Container Runtime；
- Channel/Delivery 插件样例。

完成标准：同一套 Run Protocol 可在 CI 和团队服务模式运行。

### v0.1 建议范围

只承诺：

- Python 3.11+ 标准库 Core；
- SQLite Store；
- CLI/SDK Event Source；
- 声明式 Rule；
- Command Runner；
- Console/Desktop Channel；
- Event Ledger、Lease、Checkpoint；
- max hops / timeout / retries / concurrency；
- `emit/run/list/inspect/why/replay`；
- Fake Plugin 和 Contract Test Kit。

飞书、GitHub、MCP、Container、PostgreSQL 和复杂评测作为 v0.2 插件进入。

---

## 十九、验收标准

- [ ] 任意标准事件可以通过 Rule 派给指定 Runner；
- [ ] 相同外部事件重复投递只创建一次；
- [ ] 同一资源的多个事件可以合并，且保留原始事件引用；
- [ ] 相同工作区不会被两个默认互斥 Run 同时修改；
- [ ] Core 不包含具体模型、渠道和第三方业务调用；
- [ ] Runner 崩溃后 Lease 可恢复，迟到结果被拒绝；
- [ ] 等待审批时不保留 Runner 进程，不触发模型轮询；
- [ ] 审批后可从 Checkpoint 恢复；
- [ ] Effect 结果未知时不会自动重复写入；
- [ ] Prompt 中的外部文本无法改变 Policy 和审批状态；
- [ ] 子任务超过 hop/预算后自动熔断并通知；
- [ ] `why` 可以解释触发事件、规则版本、Runner、审批和最终结果；
- [ ] Projection 删除后可以从 Event Ledger 重建；
- [ ] 第三方可执行插件无需 Python SDK 即可接入；
- [ ] 最小 E2E 覆盖事件 → Agent → 审批 → 恢复 → 完成。

---

## 二十、参考文档思路如何落到本方案

| 参考思路 | Livis Armor 落地方式 |
| --- | --- |
| 极小内核 | Core 只做事件、规则、派发、记账 |
| 内核不外连 | 所有网络与厂商能力在插件侧 |
| 万物皆事件 | 外部变化、审批、定时唤醒和子任务统一为 Event |
| 万物皆插件 | Event、Runner、Channel、Tool、Delivery、Evaluator 六类插件 |
| 挂起零消耗 | Checkpoint + WAITING 状态 + 新事件恢复 |
| 事件溯源 | Append-only Ledger + Projection + Outbox |
| 指令数据分离 | Trust 分区 + 外部 Policy 强制执行 |
| 跳数熔断 | remaining_hops + lineage + 全链路预算 |
| 同类事件合并 | coalesce key/window + concurrency key |
| 人工拍板 | Approval Effect hash + Channel 回调事件 |

本方案没有复制参考项目的具体实现，而是保留其有效架构原则，并补充了通用 Harness 所需的 Runner 双模式、Effect 一致性、跨语言插件、评测、Runtime 隔离和演进路径。

---

## 二十一、待评审决策

进入实现前建议确认五项：

1. 是否接受 **Python 3.11+ 标准库 Core**；
2. 是否接受 **SQLite 作为 v0.1 的权威 Event Ledger**；
3. 是否接受 **Core 与 Agent Loop 分层，Agent 以 Runner 插件存在**；
4. 是否接受 **at-least-once + 幂等 Effect**，而不是承诺不现实的跨系统 exactly-once；
5. 是否接受 **v0.1 先做本地单机自动化闭环**，飞书/GitHub/MCP 等以 v0.2 插件扩展。

这五项确认后，即可从 M0 开始实现。

---

## 二十二、方案评审记录

| 字段 | 内容 |
| --- | --- |
| 评审时间 | 待定 |
| 评审人 | 待定 |
| 评审结论 | 待评审 |

| 序号 | 评审意见 | 处理结论 |
| --- | --- | --- |
| 1 | 待补充 | 待补充 |
