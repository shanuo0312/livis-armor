# [Livis Armor][通用 Agent Harness] 技术方案设计

> 文档状态：方案初稿  
> 编写日期：2026-11-04  
> 适用范围：Livis Armor v0.1～v1.0  
> 目标读者：框架开发者、Agent 开发者、评测平台开发者

## 0. 方案结论

Livis Armor 建议首先实现为一个 **Python 异步 SDK + CLI**，核心采用端口/适配器架构，以事件流作为运行事实源。Harness 只负责执行治理，不绑定具体模型、Agent 实现、工具协议、存储或评测方法。

首期交付聚焦以下闭环：

1. 运行一个单 Agent 任务；
2. 标准化模型调用和工具调用；
3. 统一预算、超时、取消、权限和重试策略；
4. 将每次运行完整记录为可查询、可回放的 Trace；
5. 批量运行 Task Suite 并生成可比较的评测结果；
6. 通过插件机制接入新模型、工具、存储和评测器。

v0.1 不建设 Web 控制台、分布式调度平台和复杂多 Agent DSL。它们应在核心契约稳定后，以外层适配器或独立服务演进，避免核心框架过早平台化。

---

## 一、项目描述

| 字段 | 说明 |
| --- | --- |
| 项目名称 | Livis Armor |
| 关联需求 | 构建、运行、调试和评测 LLM Agent 的通用 Harness 框架 |
| 应用/模块 | Core、Agent、Model、Tool、Runtime、Trace、Evaluation、CLI、Plugin |
| 关联应用/模块 | 模型厂商 SDK、MCP Server、本地/容器运行时、可观测平台、CI 系统 |
| 影响范围 | 新建项目，无存量兼容负担；首期以本地开发与 CI 评测为主 |
| 当前仓库状态 | 仅有 README 概念草案，尚无实现和既定依赖 |

### 1.1 背景

不同 Agent 框架往往将模型访问、思考循环、工具执行、上下文拼装、日志和评测耦合在一起，导致：

- 同一个 Agent 难以切换模型、工具实现或运行环境；
- 失败重试和超时语义不一致，容易重复执行有副作用的工具；
- 运行过程无法准确重现，问题只能依赖普通日志排查；
- 不同 Agent 的耗时、Token、工具调用和任务成功率不可直接比较；
- 评测代码与生产运行代码分叉，评测结果失真。

### 1.2 建设目标

| 目标 | 验收口径 |
| --- | --- |
| 通用接入 | 自定义 Agent、Model、Tool、Evaluator 均可只实现稳定 Protocol 接入 |
| 统一治理 | 每个 Run 均受步骤、时间、Token、费用、工具调用次数等预算约束 |
| 完整追踪 | 模型请求、工具调用、策略决策、状态变更、错误和产物均形成结构化事件 |
| 可恢复 | 可从持久化 checkpoint 恢复非终态 Run；恢复不会静默重复副作用 |
| 可评测 | 同一 Task Suite 可选择不同 Agent/模型配置批量执行并比较 |
| 可扩展 | 新插件无需修改核心模块；核心不导入任何厂商 SDK |
| 可测试 | Harness 核心可使用 Fake Model、Fake Tool 和内存 Store 完成确定性测试 |

### 1.3 非目标

首期明确不包含：

- 通用工作流/BPM 平台；
- 模型训练、微调和向量数据库能力；
- 生产级多租户 SaaS 控制面；
- 用一个 DSL 表达所有多 Agent 协作模式；
- 在同一 Python 进程内“安全沙箱化”不可信代码；
- 对随机模型输出提供字节级确定性重放。

### 1.4 关键假设

- 主实现语言采用 Python，目标运行时为 Python 3.11+；
- 首期主要面向开发机、单机 Runner 和 CI；
- 默认工具是可信的进程内函数，不可信工具必须选择子进程或容器 Runtime；
- 多 Agent 通过“Agent 作为可调度任务”逐步扩展，不在核心循环中写死角色协作逻辑；
- 本地事件存储为默认实现，但所有核心组件只依赖存储端口。

---

## 二、总体设计

### 2.1 设计原则

1. **核心小、边界硬**：核心只保留执行状态机、稳定数据契约和扩展端口。
2. **事件优先**：Run 的过程以不可变事件记录，普通日志只是事件的展示方式之一。
3. **策略与机制分离**：Harness 提供超时、权限、上下文、重试等机制，具体规则由 Policy 决定。
4. **异步优先、同步友好**：内部统一 `async`，SDK 可提供同步包装，但不维护两套实现。
5. **失败显式化**：超时、取消、预算耗尽、权限拒绝和适配器错误必须是不同的终态或错误类型。
6. **副作用保守**：模型请求可按策略重试；工具调用只有声明幂等且具备幂等键时才可自动重试。
7. **本地优先、可服务化**：本地 CLI 开箱可用，未来服务端复用同一 Core，而不是重写执行逻辑。
8. **Schema 可演进**：配置、事件、Trace 和插件契约均带版本，变更遵循兼容规则。

### 2.2 系统上下文

```mermaid
flowchart LR
    U[SDK / CLI / CI] --> H[Livis Armor Harness]
    H --> A[Agent 实现]
    H --> M[Model Adapter]
    H --> T[Tool Registry]
    H --> R[Runtime Adapter]
    H --> S[Trace / State Store]
    H --> E[Evaluator]

    M --> MP[OpenAI / Anthropic / Local Model]
    T --> LT[Python Tool]
    T --> MCP[MCP Tool]
    R --> IP[In-process]
    R --> SP[Subprocess / Container]
    S --> FS[JSONL / Artifact Files]
    S --> DB[SQLite / PostgreSQL / Object Storage]
    S --> OT[OpenTelemetry Backend]
```

### 2.3 逻辑架构

```mermaid
flowchart TB
    subgraph Entry[接入层]
        SDK[Python SDK]
        CLI[CLI]
        API[可选 HTTP API]
    end

    subgraph App[应用编排层]
        RS[Run Service]
        BS[Batch / Suite Service]
        RPS[Replay Service]
    end

    subgraph Core[Harness Core]
        SM[Run State Machine]
        LOOP[Step Loop]
        CTX[Context Builder]
        BUD[Budget Manager]
        POL[Policy Chain]
        DISP[Action Dispatcher]
    end

    subgraph Ports[稳定端口]
        AP[Agent Protocol]
        MP[Model Protocol]
        TP[Tool Protocol]
        RP[Runtime Protocol]
        EP[Event Store Protocol]
        EV[Evaluator Protocol]
        APPROVE[Approval Provider]
    end

    subgraph Infra[适配器层]
        PROVIDERS[模型厂商适配器]
        TOOLS[Python / MCP 工具]
        RUNTIMES[进程内 / 子进程 / 容器]
        STORES[Memory / JSONL / SQLite / OTLP]
        GRADERS[规则 / 代码 / LLM Judge]
    end

    Entry --> App --> Core --> Ports --> Infra
```

### 2.4 两类 Agent 接入模式

“通用”不应强制所有 Agent 把自己的循环交给 Harness。因此提供两种模式，共享 Task、Runtime、Trace、Budget 和 Evaluation：

| 模式 | 契约 | Harness 职责 | 适用场景 |
| --- | --- | --- | --- |
| Managed Loop | `StepAgent.next_action()` | Harness 管理上下文、循环、工具调度和终止条件 | 新开发 Agent、需要细粒度治理和回放 |
| Delegated Loop | `RunnableAgent.run()` | Harness 将 Agent 视为黑盒，包裹预算、Runtime、事件和评测 | 接入已有 LangGraph/自研 Agent，减少迁移成本 |

Managed Loop 是首期主路径。Delegated Loop 的 Trace 粒度取决于被接入 Agent 主动上报的事件；文档和评测结果必须标注 `trace_level`，避免把黑盒运行与完整追踪错误比较。

### 2.5 功能拆分

```mermaid
mindmap
  root((Livis Armor))
    Core
      Run 状态机
      Step 循环
      预算与终止
      取消与恢复
    Agent
      Managed Loop
      Delegated Loop
      Context Builder
    Model
      统一消息协议
      Tool Call 归一化
      流式响应
      Usage 与错误映射
    Tool
      注册与发现
      JSON Schema 校验
      权限与审批
      并发与幂等
    Runtime
      进程内
      子进程
      容器扩展
    Trace
      结构化事件
      Checkpoint
      Artifact
      Replay
    Evaluation
      Suite 批量执行
      确定性指标
      自定义 Grader
      对比报告
    Extensibility
      Entry Point 插件
      MCP 适配器
      Hook Middleware
```

---

## 三、核心领域模型

### 3.1 业务对象

| 对象 | 作用 | 关键字段 |
| --- | --- | --- |
| `TaskSpec` | 一次任务的声明 | `id`、`input`、`expected`、`metadata`、`runtime`、`budget` |
| `RunSpec` | Task 与 Agent/配置绑定后的执行计划 | `task`、`agent_ref`、`tools`、`policies`、`seed` |
| `Run` | 一次执行实例 | `run_id`、`status`、`started_at`、`ended_at`、`cursor` |
| `Step` | Managed Loop 的一次 Agent 决策 | `step_no`、`input_state`、`action`、`usage` |
| `AgentAction` | Agent 的标准动作 | `message`、`tool_calls`、`finish`、`request_input` |
| `ToolSpec` | 可暴露给 Agent 的工具定义 | `name`、`description`、`input_schema`、`output_schema`、`effects` |
| `ToolCall` | 一次工具调用请求 | `call_id`、`name`、`arguments`、`idempotency_key` |
| `ToolResult` | 工具调用结果 | `content`、`structured_content`、`is_error`、`artifacts` |
| `RunEvent` | 不可变运行事件 | `schema_version`、`run_id`、`seq`、`type`、`payload`、`timestamp` |
| `Checkpoint` | 可恢复状态快照 | `run_id`、`event_seq`、`state`、`pending_effects` |
| `Artifact` | 大文件或二进制产物引用 | `artifact_id`、`media_type`、`uri`、`sha256`、`size` |
| `EvaluationResult` | 单个 Grader 的结果 | `grader`、`score`、`passed`、`reason`、`evidence` |
| `RunResult` | 对外统一运行结果 | `status`、`output`、`usage`、`trace_ref`、`evaluations` |

### 3.2 Run 状态机

```mermaid
stateDiagram-v2
    [*] --> CREATED
    CREATED --> RUNNING: start
    RUNNING --> WAITING_TOOL: tool_call
    RUNNING --> WAITING_APPROVAL: policy requires approval
    RUNNING --> WAITING_INPUT: agent requests input
    WAITING_APPROVAL --> RUNNING: approved
    WAITING_APPROVAL --> FAILED: denied and non-recoverable
    WAITING_TOOL --> RUNNING: tool results appended
    WAITING_INPUT --> RUNNING: input supplied
    RUNNING --> SUCCEEDED: finish
    RUNNING --> BUDGET_EXHAUSTED: budget exceeded
    RUNNING --> TIMED_OUT: deadline reached
    RUNNING --> CANCELLED: cancel requested
    RUNNING --> FAILED: unhandled error
    WAITING_TOOL --> FAILED: tool failure not recoverable
    SUCCEEDED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
    TIMED_OUT --> [*]
    BUDGET_EXHAUSTED --> [*]
```

终态必须互斥。`ToolResult.is_error=true` 不自动等于 Run 失败：Harness 将错误结果返回给 Agent，由 Agent 决定修正参数、选择其他工具或结束；只有策略判定不可恢复或循环本身异常时进入 `FAILED`。

### 3.3 事件模型

推荐的基础事件类型：

- `run.created`、`run.started`、`run.status_changed`、`run.finished`；
- `step.started`、`step.finished`；
- `model.requested`、`model.chunk_received`、`model.responded`、`model.failed`；
- `tool.requested`、`tool.authorized`、`tool.started`、`tool.finished`、`tool.failed`；
- `approval.requested`、`approval.resolved`；
- `budget.updated`、`budget.exhausted`；
- `checkpoint.saved`、`artifact.created`；
- `evaluation.started`、`evaluation.finished`。

事件约束：

1. 同一 Run 内 `seq` 严格单调递增，作为重放顺序；
2. `event_id` 全局唯一，写入接口支持幂等；
3. `timestamp` 用 UTC，展示层转换时区；
4. Event payload 只存小型、可序列化数据，大内容转为 Artifact 引用；
5. 敏感信息必须在进入 Store 前脱敏，不能依赖展示层补救；
6. Schema 版本采用整数主版本，读取器至少支持当前版本和前一版本；
7. 事件记录“发生了什么”，普通日志记录“如何排障”，两者不能互相替代。

### 3.4 本地存储布局

```text
.livis/
└── runs/
    └── <run_id>/
        ├── manifest.json
        ├── events.jsonl
        ├── checkpoints/
        │   └── <event_seq>.json
        └── artifacts/
            └── <artifact_id>
```

`events.jsonl` 是默认事实源，`manifest.json` 是便于快速查看的派生摘要。写入流程使用临时文件、`fsync` 和原子重命名；单个 Run 同一时刻只允许一个 Writer。批量查询性能不足时再引入 SQLite 索引，不能让 SQLite 反向成为核心事件契约。

---

## 四、核心接口设计

### 4.1 稳定 Protocol

以下代码用于说明边界，具体字段在实现阶段以 Pydantic 模型补全：

```python
from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol


class StepAgent(Protocol):
    async def next_action(self, context: "TurnContext") -> "AgentAction": ...


class RunnableAgent(Protocol):
    async def run(self, context: "RunContext") -> "AgentOutput": ...


class ModelAdapter(Protocol):
    async def complete(self, request: "ModelRequest") -> "ModelResponse": ...
    def stream(self, request: "ModelRequest") -> AsyncIterator["ModelChunk"]: ...


class Tool(Protocol):
    @property
    def spec(self) -> "ToolSpec": ...
    async def invoke(self, context: "ToolContext", arguments: dict[str, Any]) -> "ToolResult": ...


class Runtime(Protocol):
    async def execute(self, request: "ExecutionRequest") -> "ExecutionResult": ...


class EventStore(Protocol):
    async def append(self, event: "RunEvent", expected_seq: int) -> None: ...
    def read(self, run_id: str, after_seq: int = 0) -> AsyncIterator["RunEvent"]: ...


class Evaluator(Protocol):
    async def evaluate(self, task: "TaskSpec", result: "RunResult") -> "EvaluationResult": ...
```

兼容规则：

- 核心 Protocol 只使用 `livis_armor.contracts` 中的公共类型；
- 公共模型增加可选字段属于兼容变更，删除/改义字段属于主版本变更；
- 适配器不得向核心泄漏厂商原始对象，原始响应可经脱敏后挂入 `metadata` 或 Artifact；
- `ToolSpec` 使用 JSON Schema 描述输入输出，确保本地函数、远程 HTTP 和 MCP 工具可以统一表达。

### 4.2 SDK 入口

```python
from livis_armor import Harness, Task
from livis_armor.agents import ReActAgent
from livis_armor.models import load_model

agent = ReActAgent(model=load_model("openai:gpt-5"))

harness = Harness(
    agent=agent,
    tools=[weather_tool],
    policies=[default_permission_policy],
)

result = await harness.run(
    Task(input="查询北京天气并给出出行建议"),
    max_steps=12,
    timeout_s=120,
)
```

`Harness` 是 Facade，不承载具体实现。高级用户可以直接组装 `RunService`、`EventStore` 和各类 Policy。

### 4.3 CLI

```text
livis run <task.yaml> [--config livis.yaml] [--output json]
livis eval <suite.yaml> [--matrix model=...] [--concurrency N]
livis inspect <run-id> [--events] [--json]
livis replay <run-id> [--mode display|simulate|resume]
livis plugins list
livis config validate <file>
```

三种 replay 语义必须区分：

- `display`：只按事件顺序展示，不执行任何副作用；
- `simulate`：使用历史模型/工具结果重新驱动状态机，用于验证 Core 逻辑；
- `resume`：从 checkpoint 继续真实执行，必须检查待处理副作用和幂等条件。

### 4.4 配置

```yaml
schema_version: 1

agent:
  type: react
  model: openai:default

models:
  openai:default:
    adapter: livis_openai
    model: gpt-5
    api_key: ${secret:OPENAI_API_KEY}
    timeout_s: 60

run:
  max_steps: 30
  timeout_s: 300
  budgets:
    max_input_tokens: 100000
    max_output_tokens: 20000
    max_tool_calls: 50
    max_cost_usd: 2.00

tools:
  allow: [weather, calculator]
  parallelism: 4

trace:
  store: jsonl
  path: .livis/runs
  record_stream_chunks: false
  content_capture: redacted
```

配置优先级建议为：显式 SDK 参数 > CLI 参数 > 项目配置 > 用户配置 > 默认值。Secret 只能以引用形式出现在配置对象中，解析值不能写入事件、异常消息或导出的报告。

---

## 五、详细设计

### 5.1 Managed Loop 执行流程

```mermaid
sequenceDiagram
    actor C as SDK/CLI
    participant H as Harness
    participant S as Event Store
    participant A as StepAgent
    participant P as Policy Chain
    participant T as Tool Dispatcher
    participant E as Evaluator

    C->>H: run(TaskSpec)
    H->>S: append(run.created/start)
    loop 未终止且预算允许
        H->>H: build TurnContext
        H->>A: next_action(context)
        A-->>H: AgentAction
        H->>S: append(step/model events)
        alt finish
            H->>H: validate final output
        else tool_calls
            H->>P: authorize(tool calls)
            P-->>H: allow / deny / require approval
            H->>T: invoke allowed calls
            T-->>H: ToolResult[]
            H->>S: append(tool events + checkpoint)
        else request_input
            H->>S: append(waiting_input)
        end
        H->>H: update budget and termination
    end
    H->>E: evaluate(task, result)
    E-->>H: EvaluationResult[]
    H->>S: append(run.finished)
    H-->>C: RunResult
```

主循环伪代码：

```python
async def run(spec: RunSpec) -> RunResult:
    state = await initialize(spec)
    try:
        async with total_deadline(spec.timeout_s):
            while not state.is_terminal:
                budget.assert_available(state.usage)
                action = await agent.next_action(context_builder.build(state))
                action = await policies.before_action(state, action)
                state = await reducer.apply(state, action)

                if action.tool_calls:
                    results = await tool_dispatcher.execute(action.tool_calls, state)
                    state = await reducer.apply_tool_results(state, results)

                await checkpoints.maybe_save(state)
    except CancelledError:
        state = await terminate(state, CANCELLED)
        raise
    except BudgetExceeded:
        state = await terminate(state, BUDGET_EXHAUSTED)
    except TimeoutError:
        state = await terminate(state, TIMED_OUT)
    except Exception as exc:
        state = await fail(state, exc)

    return await finalize_and_evaluate(state)
```

### 5.2 上下文管理

`ContextBuilder` 负责把 Run State 投影为 Agent 可消费的上下文，不修改事实源：

1. 固定系统指令；
2. Task 输入与约束；
3. 可见工具 Schema；
4. 历史消息和 ToolResult；
5. 剩余预算、当前工作目录、Runtime 能力等环境信息；
6. 可选的历史摘要或检索结果。

上下文超限策略通过 `ContextPolicy` 插件实现，推荐顺序为：去除不可见元数据 → 截断大 ToolResult 并保留 Artifact 引用 → 压缩早期历史 → 拒绝继续。摘要本身也是模型调用，必须记录事件和 Token 使用，不能“免费”发生。

### 5.3 Model Adapter

统一模型请求/响应至少覆盖：

- 文本和多模态 Content Block；
- system/user/assistant/tool 等角色；
- 结构化输出 Schema；
- 零个或多个 Tool Call；
- 流式增量；
- finish reason；
- input/output/cache/reasoning Token 使用量；
- 厂商 request id、速率限制信息和原始错误类型。

错误统一映射为：

| 错误 | 默认是否重试 | 说明 |
| --- | --- | --- |
| `ModelRateLimited` | 是 | 尊重 `Retry-After`，加入退避和随机抖动 |
| `ModelUnavailable` | 是 | 网络或 5xx，受总 deadline 约束 |
| `ModelTimeout` | 可配置 | 单请求超时，不得突破 Run deadline |
| `ModelAuthenticationError` | 否 | 立即失败，不打印凭据 |
| `ModelBadRequest` | 否 | 配置、Schema 或上下文问题 |
| `ModelContentRejected` | 否 | 内容策略拒绝，保留安全的错误摘要 |

适配器重试必须生成独立 attempt 事件；Usage 和费用按所有实际 attempt 累计，避免评测低估成本。

### 5.4 Tool Registry 与执行

`ToolRegistry` 负责工具注册、名称冲突检测、Schema 校验和按当前身份过滤可见工具。`ToolDispatcher` 负责执行，不负责选择工具。

`ToolSpec.effects` 建议声明：

```text
read_only | idempotent_write | non_idempotent_write | destructive
```

执行规则：

- 参数在进入 Tool 前用 JSON Schema 严格校验；
- `read_only` 可按配置并行；写工具默认串行；
- 多个 Tool Call 并行执行时，结果按原始 call 顺序写回 Agent，上报事件仍保留实际时间；
- `non_idempotent_write` 和 `destructive` 默认要求显式 Policy 放行；
- 自动重试仅允许 `read_only` 或具备稳定 `idempotency_key` 的 `idempotent_write`；
- Tool 标准输出不得无限增长，超限内容转 Artifact，并向 Agent 返回摘要和引用；
- 工具列表对模型保持稳定排序，提高缓存命中并减少非必要提示变化。

MCP 作为可选 `McpToolProvider` 接入，将远端 tool schema 和结果映射到内部契约。核心不能直接依赖某一版 MCP SDK，以便协议升级时只替换适配器。

### 5.5 Policy Chain

Policy 是顺序执行的纯决策链，主要扩展点包括：

- `PermissionPolicy`：身份、工具白名单、路径/域名/资源范围；
- `ApprovalPolicy`：哪些调用需要人工确认；
- `BudgetPolicy`：步骤、Token、费用、时间和工具次数；
- `RetryPolicy`：按错误类别、幂等性和 deadline 决定是否重试；
- `ContentPolicy`：输入输出脱敏和内容限制；
- `ContextPolicy`：上下文裁剪和压缩；
- `TerminationPolicy`：完成、停滞、循环检测和失败阈值。

Policy 决策也必须事件化，并记录 Policy 名称、版本、输入摘要和理由，便于回答“为什么这个工具被拒绝”。

### 5.6 Runtime 与隔离

| Runtime | 隔离能力 | 性能 | 适用场景 |
| --- | --- | --- | --- |
| `InProcessRuntime` | 无安全边界 | 高 | 可信 Python Tool、单元测试 |
| `SubprocessRuntime` | 进程、环境变量、工作目录级隔离 | 中 | CLI、代码执行、超时强杀 |
| `ContainerRuntime` | 文件系统、网络、资源配额隔离 | 低 | 不可信代码、生产评测 |
| `RemoteRuntime` | 取决于远端平台 | 中 | 集群执行、专用沙箱服务 |

必须在文档和类型名上明确：线程、虚拟环境和普通 Python import 不是安全沙箱。容器 Runtime 需要默认只读根文件系统、临时工作区、网络 deny-by-default、CPU/内存/PID 限额和非 root 用户。

### 5.7 Checkpoint 与恢复

Checkpoint 不应在每个流式 chunk 后保存，而应在可恢复边界保存：

- Agent Action 已完整产生；
- 一组 ToolResult 已持久化；
- 人工审批或输入进入等待态；
- Run 进入终态。

恢复步骤：

1. 读取最新有效 checkpoint；
2. 校验 checkpoint 对应事件 hash 和 schema version；
3. 重放其后的事件；
4. 检查是否存在“已开始、未知是否完成”的副作用；
5. 仅在工具可通过幂等键查询/重放时自动继续，否则进入人工处理态。

### 5.8 Evaluation

评测分三层：

| 层次 | 示例 | 特点 |
| --- | --- | --- |
| 运行指标 | 延迟、步骤数、Token、费用、工具错误率 | 完全由事件计算，确定性高 |
| 规则 Grader | exact match、regex、JSON Schema、文件/测试结果 | 可复现，应优先使用 |
| 模型 Grader | 相关性、完整性、风格、安全性 | 有随机性，必须记录 Judge 模型和 rubric |

Suite 文件应声明 Task、重复次数、超时、标签和 Grader。矩阵评测将 Agent 配置、模型和 Prompt 版本展开，但并发数受 Provider 和 Runtime 各自的 limiter 约束。

为保证比较有效：

- 报告必须包含 Harness 版本、插件版本、模型标识、配置 hash、Task 数据集版本和时间；
- 随机模型建议重复执行并报告均值、标准差和置信区间，而非只比较单次分数；
- LLM Judge 默认盲化候选名称，并支持交换 A/B 顺序检测位置偏差；
- 失败 Run 不能从平均耗时和成本中静默剔除。

### 5.9 Plugin 机制

使用 Python package metadata entry points 发现插件：

```toml
[project.entry-points."livis_armor.models"]
openai = "livis_openai:plugin"

[project.entry-points."livis_armor.tools"]
mcp = "livis_mcp:plugin"

[project.entry-points."livis_armor.evaluators"]
semantic = "livis_eval_semantic:plugin"
```

建议的插件组：

- `livis_armor.agents`
- `livis_armor.models`
- `livis_armor.tools`
- `livis_armor.runtimes`
- `livis_armor.stores`
- `livis_armor.evaluators`

插件先读取 metadata 并检查 `api_version`，通过后才实例化。插件加载失败应隔离为诊断信息，除非当前配置明确依赖该插件，否则不能导致整个 CLI 无法启动。

---

## 六、技术选型

| 领域 | 选型 | 理由 |
| --- | --- | --- |
| 语言 | Python 3.11+ | Agent 生态完整；`TaskGroup`、`asyncio.timeout` 支持结构化并发和取消 |
| 并发模型 | `asyncio` | 模型和工具调用以 I/O 为主；核心减少额外抽象依赖 |
| 数据契约 | Pydantic v2 | 类型校验、序列化与 JSON Schema 生成统一，适合配置/事件/工具边界 |
| CLI | Typer | 类型提示驱动，适合构建多级 CLI，开发体验稳定 |
| HTTP 客户端 | HTTPX | 同步/异步接口完整，便于厂商适配器和 OTel 插桩 |
| 默认持久化 | JSONL + 文件 Artifact | 本地透明、易调试、可版本控制测试样例，无外部服务依赖 |
| 可选索引 | SQLite | 单机批量查询和报告足够；不进入核心契约 |
| 可观测性 | 内部 RunEvent + OpenTelemetry | RunEvent 保留 Agent 语义，OTel 对接通用 traces/metrics 后端 |
| 插件发现 | `importlib.metadata.entry_points` | Python 标准机制，第三方包可独立发布 |
| 测试 | pytest + pytest-asyncio + Hypothesis | 单元、异步和状态机性质测试 |
| 工程质量 | Ruff + Pyright/Mypy + coverage | 统一格式/静态检查/覆盖率门禁 |
| 包管理/构建 | `pyproject.toml` + uv（开发工具） | 锁定依赖和快速 CI；运行时不依赖 uv |

依赖分层：

- `livis-armor-core`：Pydantic，尽量不包含厂商依赖；
- `livis-armor-cli`：Typer、Rich；
- Extra：`openai`、`anthropic`、`mcp`、`otel`、`sqlite` 等按需安装；
- 厂商适配器成熟后可拆分为独立 distribution，避免核心依赖膨胀。

### 6.1 方案取舍

| 决策 | 采用 | 暂不采用 | 原因 |
| --- | --- | --- | --- |
| 核心形态 | SDK + CLI | 先做常驻服务 | 本地研发和 CI 是最短闭环，服务化可复用 Core |
| 执行记录 | 事件流 + checkpoint | 只打普通日志 | 支持重放、恢复、评测和审计 |
| 编排 | 有限状态机 | 首期引入通用 DAG 引擎 | Agent 循环不是一般 DAG；过早引入会增加语义冲突 |
| 存储 | JSONL 默认、端口可替换 | 首期强依赖 PostgreSQL | 降低启动成本并保持部署中立 |
| 并发 | asyncio | 自研线程池调度器 | 调用主要为 I/O，标准库已有结构化并发能力 |
| 工具协议 | 内部 Tool Protocol + MCP Adapter | 直接以 MCP 作为内部模型 | 防止外部协议版本变化控制核心设计 |
| 多 Agent | 后续通过子任务/监督者扩展 | 在 v0.1 内建复杂角色 DSL | 先稳定单 Agent Run 语义和 Trace |

---

## 七、工程结构

```text
livis-armor/
├── pyproject.toml
├── README.md
├── src/livis_armor/
│   ├── contracts/          # 公共 Pydantic 模型、枚举、版本
│   ├── core/               # 状态机、Reducer、主循环、错误体系
│   ├── agents/             # StepAgent/RunnableAgent 与内置简单 Agent
│   ├── models/             # Model Protocol 与通用归一化逻辑
│   ├── tools/              # Tool Protocol、Registry、Dispatcher
│   ├── policies/           # Budget/Permission/Retry/Termination
│   ├── runtimes/           # 进程内、子进程 Runtime
│   ├── trace/              # Event Bus、Store、Checkpoint、Replay
│   ├── evaluation/         # Task/Suite/Grader/Report
│   ├── plugins/            # Entry point 发现、兼容性检查
│   ├── config/             # 配置加载、合并、SecretRef
│   └── cli/                # Typer commands
├── plugins/
│   ├── livis-openai/
│   ├── livis-anthropic/
│   ├── livis-mcp/
│   └── livis-otel/
├── examples/
│   ├── hello-agent/
│   ├── tool-agent/
│   └── eval-suite/
├── tests/
│   ├── unit/
│   ├── contract/
│   ├── integration/
│   └── golden/
└── docs/
```

首期也可保留单 distribution，通过 extras 隔离依赖；目录边界应从第一天建立，待发布和维护需求明确后再拆包。

---

## 八、DFX 设计

### 8.1 可靠性

| 目标 | 措施 | 验证方式 |
| --- | --- | --- |
| Run 终态一致 | 单写者、期望 seq、状态转换表 | 状态机性质测试 |
| 进程异常后可诊断 | 事件先写后推进、原子 checkpoint | Kill 进程故障注入 |
| 不重复危险副作用 | effect 声明、幂等键、未知状态人工介入 | 重启/超时集成测试 |
| 取消可传播 | 结构化并发，保留 `CancelledError`，`finally` 清理 | 模型/工具执行中取消测试 |
| 局部故障不扩散 | Provider/Tool 各自 limiter 与 timeout | 延迟、限流、5xx 注入 |

### 8.2 可扩展性

- 核心服务无全局可变状态，Harness 实例可并行运行；
- Provider 和 Runtime 分别设置并发阈值，避免一个慢工具占满所有 Run；
- EventStore、ArtifactStore、Model、Tool、Evaluator 均面向 Protocol；
- 单机成熟后，可将 `RunService` 放入 Worker，外部 Scheduler 只投递 `RunSpec`；
- Run 内事件天然按 `run_id` 分区，未来可映射到消息流或分布式 Store。

### 8.3 可观测性

内部事件与 OTel 信号分工：

- RunEvent：完整、可重放、具备业务语义；
- Trace Span：跨进程时延和依赖拓扑；
- Metric：聚合后的吞吐、错误率、延迟、Token 和费用；
- Log：框架自身诊断，不默认复制 Prompt/Response 内容。

推荐 Span 层级：`run` → `step` → `model.request` / `tool.call` / `evaluation`。所有事件包含 `trace_id`、`span_id`（启用 OTel 时）和 `run_id`。

关键指标：

- `runs_total{status,agent}`；
- `run_duration_seconds`；
- `model_requests_total{provider,model,outcome}`；
- `model_tokens_total{direction,provider,model}`；
- `tool_calls_total{tool,outcome,effect}`；
- `tool_duration_seconds{tool}`；
- `budget_exhausted_total{dimension}`；
- `evaluation_score{suite,grader}`。

指标标签禁止使用 `run_id`、完整模型请求 ID、用户输入等高基数字段。

### 8.4 安全性

1. Secret 以 `SecretRef` 传递，禁止序列化和 `repr`；
2. Prompt、Tool 参数和结果按 `content_capture` 策略选择 full/redacted/metadata-only；
3. 路径工具必须基于解析后的工作区根目录做边界检查，防止 `..` 和符号链接逃逸；
4. 网络工具执行域名/IP allowlist，防范 SSRF 和访问云元数据地址；
5. 破坏性工具默认人工审批，CLI 非交互模式下默认拒绝而不是自动通过；
6. 插件与宿主同权限，插件签名/来源校验是供应链措施，不等于运行时沙箱；
7. Trace 导出前再次执行脱敏扫描，但不能替代写入前脱敏；
8. Artifact 使用 hash 校验，下载/解压限制大小与路径，防范 Zip Slip 和资源耗尽。

### 8.5 可维护性

- Core 不允许导入 `plugins` 或具体 Provider 包；
- 公共类型只放在 `contracts`，避免循环依赖；
- ADR 记录核心决策，Schema 变更附迁移说明；
- 所有外部适配器必须通过统一 contract test；
- 公共 API 遵循语义化版本，实验接口位于 `experimental` 命名空间；
- 代码质量门禁：格式/静态检查通过，核心分支覆盖率建议不低于 85%。

### 8.6 可测试性

| 测试层 | 重点 |
| --- | --- |
| 单元测试 | Reducer、预算计算、Schema、错误映射、Policy |
| 性质测试 | 非法状态转换、事件序列、预算永不为负、终态互斥 |
| Contract Test | 所有 Model/Tool/Store/Runtime 插件遵守统一契约 |
| 集成测试 | Fake Model + Fake Tool 完整 Loop，超时/取消/重试/审批 |
| Golden Test | 固定事件流重放后得到固定 RunResult 和报告 |
| 故障注入 | 进程退出、写盘失败、半完成工具、429/5xx、流中断 |
| 端到端测试 | CLI 运行示例 Suite，验证文件、退出码和 JSON 输出 |

模型厂商真实调用放在独立、可选的 nightly 测试中，不能成为普通 PR 的稳定性依赖。

### 8.7 性能目标

首期性能重点是 Harness 自身开销可控，而非追求模型调用之外的极限 TPS：

- 不含模型/工具耗时时，单 Step 框架额外 P95 延迟目标 < 10 ms；
- 关闭流 chunk 持久化时，事件写入不阻塞模型流消费；
- 100 个轻量 Fake Run、并发 20 的批量评测可稳定完成；
- 大内容不进入事件行，单个事件建议上限 256 KiB；
- 所有队列必须有界，背压策略可配置且有指标。

---

## 九、错误码与退出码

库内部使用类型化异常，对外 `RunResult` 使用稳定状态和错误分类，不暴露厂商异常字符串作为机器协议。

建议 CLI 退出码：

| 退出码 | 含义 |
| --- | --- |
| 0 | Run/Suite 按定义完成；评测是否通过由命令参数决定是否影响退出码 |
| 2 | 配置或参数错误 |
| 3 | Agent/Model/Tool 插件加载错误 |
| 4 | Run 执行失败 |
| 5 | 超时或预算耗尽 |
| 6 | 被取消或审批拒绝 |
| 7 | Trace/Store 损坏或恢复失败 |

机器可读输出始终写 stdout，诊断日志写 stderr，避免破坏 CI JSON 管道。

---

## 十、实施计划

### 10.1 里程碑

| 阶段 | 范围 | 主要交付物 | 完成标准 |
| --- | --- | --- | --- |
| M0：骨架 | 工程与 Contracts | `pyproject`、公共模型、错误体系、CI | 安装、lint、test、build 通过 |
| M1：最小运行闭环 | Core + Fake Agent/Model/Tool | 状态机、Loop、Budget、Memory Store | 可确定性运行并覆盖所有终态 |
| M2：工具与 Trace | Registry、Policy、JSONL、Replay | 本地 Tool、权限、checkpoint、inspect | 中断后可 display/simulate replay |
| M3：模型适配 | 首个真实 Provider + streaming | Model Adapter、Usage、重试 | 示例 Agent 可完成真实工具任务 |
| M4：评测 | Task/Suite/Grader/Report | 批量并发、JSON/CSV 报告 | 两组配置可重复对比 |
| M5：扩展生态 | Entry points、MCP、OTel | 插件 SDK、contract test kit | 第三方插件不改 Core 即可安装 |
| M6：多 Agent/服务化探索 | 子任务、远端 Worker | 实验接口与 ADR | 不破坏单 Agent 契约 |

### 10.2 v0.1 最小交付范围

建议 v0.1 只承诺：

- `StepAgent`；
- 一个内置 ReAct 风格 Agent；
- 一个 Model Adapter；
- Python Function Tool；
- In-process Runtime；
- Memory + JSONL Event Store；
- max steps / timeout / Token / tool calls 预算；
- CLI `run`、`inspect`、`eval`；
- 规则型 Grader；
- Fake 组件和 contract test kit。

`RunnableAgent`、MCP、Subprocess/Container Runtime、OTel 和恢复执行可在 v0.2 进入，接口在 v0.1 预留但不承诺完整实现。

### 10.3 工作量粗估

以下为 1 名熟悉 Python 异步与 Agent SDK 的开发者估算，不含 Web UI 和生产部署：

| 工作包 | 估算 |
| --- | --- |
| M0 + M1 | 5～8 人日 |
| M2 | 5～7 人日 |
| M3 | 4～6 人日/Provider |
| M4 | 5～8 人日 |
| M5 | 6～10 人日 |
| 文档、示例、稳定化 | 5～8 人日 |
| v0.1 合计 | 约 24～37 人日 |

---

## 十一、验收标准

### 11.1 功能验收

- [ ] 用户可通过 SDK 和 YAML + CLI 运行同一任务；
- [ ] 替换 Model Adapter 无需修改 Agent 和 Harness Core；
- [ ] 工具参数错误可作为 ToolResult 返回 Agent 修正；
- [ ] max steps、deadline、Token、工具次数任一耗尽均得到准确终态；
- [ ] Ctrl+C 可取消 Run，已启动子任务被清理；
- [ ] 每次 Run 生成完整、连续、可校验的事件序列；
- [ ] `inspect` 可查看步骤、模型、工具、预算和错误；
- [ ] `simulate replay` 不访问真实模型和工具；
- [ ] Suite 可并发执行，并导出 JSON/CSV 汇总；
- [ ] 第三方插件可通过 entry point 被发现并通过 contract test。

### 11.2 质量验收

- [ ] 核心模块无厂商 SDK import；
- [ ] 核心状态机分支测试覆盖率 ≥ 90%，项目核心整体 ≥ 85%；
- [ ] 所有公开类型均有文档和版本策略；
- [ ] Secret 不出现在 Trace、日志、异常和报告；
- [ ] 模型 429、工具超时、写盘失败、进程取消均有自动化测试；
- [ ] 至少提供 hello、tool-use、evaluation 三个可运行示例。

---

## 十二、风险与待评审决策

| 风险/决策 | 建议 | 影响 |
| --- | --- | --- |
| Python 版本下限 | 采用 3.11+ | 可直接使用 `TaskGroup`；若支持旧版本需引入兼容层 |
| 首个真实模型适配器 | 选择团队已有凭据和调用量最大的 Provider | 影响 M3 示例和 CI 成本 |
| Trace 内容默认策略 | 默认 `redacted`，生产建议 `metadata-only` | 影响调试体验与数据安全 |
| 本地索引是否首期引入 | v0.1 不引入，数据量验证后再加 SQLite | 降低复杂度，但跨 Run 查询能力有限 |
| ReAct 是否作为核心 | 作为内置示例 Agent，不进入 Core | 保持 Harness 不绑定推理范式 |
| 多 Agent 优先级 | 放到单 Agent、Trace、Eval 稳定之后 | 防止状态和恢复语义失控 |
| 插件拆包时机 | v0.1 单仓多目录，发布需求明确后拆 distribution | 降低早期发布维护成本 |

建议方案评审先确认四项：**Python 3.11+、SDK+CLI 形态、事件流作为事实源、v0.1 仅做单 Agent 闭环**。这四项一旦确认，即可进入 M0/M1 实现。

---

## 十三、参考资料

- [Python asyncio：Coroutines and Tasks](https://docs.python.org/3/library/asyncio-task.html)：`TaskGroup`、取消和超时语义。
- [Pydantic Validation](https://docs.pydantic.dev/latest/)：类型校验、序列化与 JSON Schema。
- [Python Packaging：Creating and discovering plugins](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/)：基于 package metadata entry points 的插件发现。
- [OpenTelemetry Python](https://opentelemetry.io/docs/languages/python/)：Python traces、metrics、logs 的能力和状态。
- [Model Context Protocol：Tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)：工具发现、调用、Schema 与人工确认建议。
- [Typer](https://typer.tiangolo.com/)：基于 Python 类型提示的 CLI 构建方式。

---

## 十四、方案评审记录

| 字段 | 内容 |
| --- | --- |
| 评审时间 | 待定 |
| 评审人 | 待定 |
| 评审结论 | 待评审 |

| 序号 | 评审意见 | 处理结论 |
| --- | --- | --- |
| 1 | 待补充 | 待补充 |
