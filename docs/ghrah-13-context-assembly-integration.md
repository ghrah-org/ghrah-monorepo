# 上下文装配与定时任务对接说明

代码校准基线为 `fa0bfb62`，文档复查日期为 2026-12-02。

## 1. 整体链路

```text
上游【Observer / Subject / 受信 Core 宿主】
├── 模板 + 部署配置 → Subject render.py → Core core/agents/assembly.py
│   → builder.py 拼会话的 system 前缀，base.py 为当前 Agent 注册 provider
├── 普通用户消息 → base.py::_receive_once() → 在当前分支开启用户轮次
└── 定时任务 → unit.py::schedule_task() → message_manager.py 到点投递
    → base.py::receive_atomic() → 从创建任务时的历史节点开分支
                    ↓
Core【base.py::_action()，普通对话和定时任务共用】
├── 刷新授权工具定义 → 模型适配器的 tools
├── manager.py::get_llm_messages() → 读取当前分支消息并处理窗口
├── assembly/runtime.py::assemble() → 调用 provider、装入快照和一次性通知
├── llm.generate(messages) → 有工具调用时，工具结果进入同一分支再调用模型
└── manager.py::commit_iteration_async() → 保存消息增量与请求信封
                    ↓
下游【Subject / Observer / 诊断调用方】
├── 现有 get_chain_history → 对话历史与节点 metadata
└── MessageManager 查询定时任务执行 → 按 session_id / branch_id 定位任务历史
```

与原流程相比，本轮把 Skill 目录和 Tool 发现指引从 `_action()` 内的拼接逻辑迁入装配器，把环境和成员说明从会话创建时的 system 前缀迁到请求快照，并接入开轮时间、轮次与审批明细、两阶段预算、请求回放及定时历史分支。A0 清理了旧 `catalog_text()` 与未读取的 `_skill_catalog_digest`，现行 Skill 行为见 [技能系统 §6](ghrah-04-skill-system.md#6-目录注入核心)。

## 2. 上游如何传配置

| 配置位置 | 字段 | Core 读取时机及效果 |
| --- | --- | --- |
| Agent 模板 | `prompt.system_prompt` | 创建会话时作为人格文本。仍由模板表单编辑。 |
| Agent 模板 | `context_policy.overrides.current_time_at` | 设为 `"user_turn_start"` 开启。收到一条新的人类对话输入时采集一次 UTC。默认 `null`。 |
| Agent 模板 | `context_policy.overrides.include_turn_number` | 设为 `true` 开启轮次编号、阶段及该轮待审批明细。默认 `false`。 |
| Agent 模板 | `context_policy.window.injection_budget_ratio` | 可选比例，取值 `(0, 1]`。设为 `0.2` 时，注入最多占消息窗口的 20%，同时受窗口剩余空间限制。 |
| Subject 部署 | `GHRAH_SUBJECT_PROMPT_BEHAVIOR` | 公共行为规范。新会话的系统提示词中跟在人格之后，空字符串时略去。 |
| Subject 部署 | `GHRAH_SUBJECT_ENVIRONMENT_INJECTION=true` | 注册环境快照。读取现有工作区、授权根及审批参数等说明。 |
| 直接构造 Core Agent | `AgentConfig.cluster_context_injection=True` | 注册集群成员快照。读取 Supervisor 当前注册成员的名称、简介和标签。 |

模板接口沿用 `POST /api/v1/agent-templates` 和 `PUT /api/v1/agent-templates/{template_id}`。下面是这次相关的请求片段。创建实例仍走 `POST /api/v1/projects/{project_id}/agents`，由实例请求中的 `template_id` 和 `revision` 选定模板版本。当前模板对话框已提供时间、轮次两个开关，并保留已有窗口配置。

```json
{
  "prompt": {"system_prompt": "你负责维护本项目的开发环境。"},
  "context_policy": {
    "overrides": {"current_time_at": "user_turn_start", "include_turn_number": true},
    "window": {"injection_budget_ratio": 0.2}
  }
}
```

字段传递顺序为模板表单 → Python / TS 协议 → Subject 模板存储 → `render.py::_config()` → `AgentAssemblyConfig.context` → Core `AgentConfig`。时间和轮次开关随实例配置快照保存并恢复。每个 `ActorAgent` 用自己的配置和读取函数构造 `AssemblyRuntime`。已保存会话沿用其固定 system 前缀。参见 [模板表单](../ghrah-observer-webui/packages/observer-web/src/components/config/agent-template-dialog.vue)、[协议模型](../ghrah-protocol/src/ghrah/protocol/agent_control.py)、[Subject 模板渲染](../ghrah-subject/src/ghrah/subject/agents/render.py)、[Core 配置装配](../ghrah-core/src/ghrah/core/agents/assembly.py)。

## 3. 模型请求如何装配

| 通道 | 当前内容 | 放置和保存 |
| --- | --- | --- |
| `stable` | 模板人格、部署行为规范。`stable.py` 按槽位拼接，同名槽位支持 Agent 级文本覆盖公共文本。 | 创建会话时写入 system 前缀，之后随基础消息读取。信封记录 `stable_digest`。 |
| `persistent` | 历史中的真实投递消息、显式装载的能力正文，位置由会话历史决定。 | 装配器沿用已有消息。信封 `persistent` 标出符合持久注入条件的消息位置。普通会话和工具消息也随基础消息读取。 |
| `snapshot` | `environment`、`cluster-members`、`turn-number`、`skill-catalog`。 | 每次装配读取启用的来源，相同文本在本次快照内合并，最终形成一条 `role=user`、`source=assembly:snapshot` 的尾部消息。 |
| `oneshot` | `tool-surface-guide`、`current-time`。 | 触发后登记待发，出现在快照后，各自一条 `role=user` 消息。Tool 指引发出后确认。开轮时间用于该轮首次请求。空响应重试沿用首请求中已发出的通知。 |

`InjectionSpec` 指定 `name`、`order`、`provider`、`placement`、`channel` 和可选的 `trigger_on`。`ActorAgent.__init__()` 根据工具面和各开关挑选注册项。`AssemblyRuntime` 拒绝重名注册，按 `(order, name)` 排序，用本次的 `AssemblyContext` 调用 provider。`stable` 和 `persistent` 由已有的会话消息提供，因此注册表中只放 `snapshot` 和 `oneshot`。参见 [注册契约](../ghrah-core/src/ghrah/context/assembly/spec.py)、[运行时](../ghrah-core/src/ghrah/context/assembly/runtime.py)、[Agent 调用入口](../ghrah-core/src/ghrah/agents/base.py)。

| Provider | `order` | 注册与执行条件 |
| --- | ---: | --- |
| `environment` | 100 | 开启环境说明，装配时读环境快照。 |
| `tool-surface-guide` | 100 | 有工具面时注册，`tool_surface_changed` 触发后发送。 |
| `cluster-members` | 150 | 开启集群成员说明，装配时读 Supervisor 成员。 |
| `turn-number` | 200 | 开启轮次说明，有用户轮次时输出。 |
| `current-time` | 300 | 开启开轮时间，`user_turn_start` 触发后使用采集值。 |
| `skill-catalog` | 400 | 有工具面时注册，装配时读当前授权目录。 |

- **Skill 和工具。** `skill.py` 调用当前 Agent 的 `read_skill_groups()`，已绑定技能给名称和摘要，可见但未绑定的只给名称和 `bind_member` 提示。完整正文仍按需读取；目录变化和清空沿用现有提醒规则。工具定义由 `refresh_tool_projection()` 按授权投影给模型适配器。`tool_guide.py` 只生成发现指引，渐进式工具面首次使用或版本变化时触发。集群成员快照提供发现所需的简介，实际协作消息沿原有投递链路。参见 [Skill provider](../ghrah-core/src/ghrah/context/assembly/skill.py)、[工具面数据源](../ghrah-core/src/ghrah/ability/surface/runtime.py)、[环境与成员 provider](../ghrah-core/src/ghrah/context/assembly/snapshots.py)。
- **时间、轮次与审批。** 人类输入开轮时读钟表，工具返回后的下一次模型调用仍属于同一用户轮。编号从当前分支的原始开轮消息推导，压缩视图和 Root 继承的种子历史不参与计数。`turn.py` 发编号和可确认的阶段说明，例如“这一轮已有工具返回”；等待明细从本次执行轮次仍未完成的 HITL Future 读取，最多列 8 项工具名及调用 ID。审批流程本身继续暂停等待，状态读取不会唤醒模型。参见 [时间 provider](../ghrah-core/src/ghrah/context/assembly/clock.py)、[轮次 provider](../ghrah-core/src/ghrah/context/assembly/turn.py)、[待审批查询](../ghrah-core/src/ghrah/core/hitl.py)。
- **预算与重试。** `window.py` 先处理旧历史并保护本轮输入，保留本轮工具交互，允许现有工具输出折叠策略处理过长结果。基础消息仍超限时在发送前报错。装配器以剩余窗口和可选比例为上限，按排序从后往前整项逐出，记录 `evicted`。provider 读取异常时记录 `failed`，其余项继续。模型第一次回空时只重试一次，复用基础消息和已发送的通知，刷新快照。参见 [基础窗口](../ghrah-core/src/ghrah/context/window.py)、[装配预算](../ghrah-core/src/ghrah/context/assembly/runtime.py)。

## 4. 定时任务如何接入

受信的进程内宿主在源迭代提交后调用 `CoreUnit.schedule_task()`。`agent_id` 传稳定 ID，`run_at` 传带时区的 `datetime`，`content` 传任务正文。可显式指定 `session_id`、`branch_id`。省略时选该 Agent 已持久化的当前会话及该会话当前分支。`interval_seconds=None` 表示一次性，正整数表示固定间隔。该入口要求持久化消息投递和会话路由。

```python
from datetime import UTC, datetime, timedelta

task = await core_unit.schedule_task(
    agent_id=agent_id,
    session_id=session_id,
    branch_id=branch_id,
    run_at=datetime.now(UTC) + timedelta(minutes=30),
    content="核对当前计划中的测试结果并整理摘要。",
)
```

如果创建任务时主分支走到 `N2`，登记后主分支继续到 `N4`，那么到点后任务仍从 `N2` 开自己的分支，读取截至 `N2` 的消息和本次任务正文。每次运行独立开分支，原来的当前会话与主分支选择保留。任务沿 Agent 的 Runner 排队，空闲时可以直接执行。源会话已归档时不产生新投递。任务内发出的跨 Agent 请求，其异步回复按请求来源返回执行分支；旧库中尚未消费的相关回复会补齐分支路由。参见 [Core 宿主入口](../ghrah-core/src/ghrah/core/unit.py)、[调度入口](../ghrah-core/src/ghrah/communication/message_manager.py)、[任务与投递存储](../ghrah-core/src/ghrah/communication/sqlite_message_store.py)、[分支接收](../ghrah-core/src/ghrah/agents/base.py)。

当前定时任务登记和执行查询属于 Core 进程内接口。要在 Room 验收「一分钟后提醒我」，还需接通 Agent 登记任务的入口，以及到点执行后投递回原 Room 的路径。

## 5. 下游从哪里读

### 会话消息与请求回放

- **正常对话和工具结果**读节点的 `messages_delta`，需要重建完整历史时按 Core 的链上快照和增量规则处理。Subject/Observer 沿用 `get_chain_history`，参数是 `project_id`、`agent_id`、`agent_name`、`session_id`、`branch_id` 及可选 `limit`。Subject 校验归属后转 Core `sessions.history`，返回 `nodes`，每个 `NodeView` 都带 `metadata`。参见 [请求与响应协议](../ghrah-protocol/src/ghrah/protocol/payloads/session.py)、[Subject 历史入口](../ghrah-subject/src/ghrah/subject/units/ledger.py)、[节点视图](../ghrah-protocol/src/ghrah/protocol/views/core.py)。
- **某一次实际送入模型的消息**读该节点的 `metadata.request_envelope`。`view` 按实际发送顺序列出历史位置 `{"index": n}` 或内联 `{"message": {...}}`。内联部分可包含快照、一次性通知和窗口折叠结果。`injections` 说明各 provider 的装入结果，`budget` 给窗口与注入用量，`retries` 记录空响应重试。历史节点与非普通模型调用的节点可能没有信封，应允许字段缺失。
- **Python 回放**使用 `replay_request(history, envelope)`，其中 `history` 是目标节点所在分支截至该节点重建的原始消息序列。读取节点路径时用完整历史，避免只取最后几条或套用今天的窗口策略。若 `retries` 有记录，用 `retry=True` 回放第二次发送。函数用 `assembly_digest` 校验消息序列。工具定义在信封中只有 `tool_table_hash`，回放接口的输出是消息列表。参见 [信封格式](../ghrah-core/src/ghrah/context/assembly/runtime.py)、[回放函数](../ghrah-core/src/ghrah/context/assembly/envelope.py)、[持久化回放测试](../ghrah-core/tests/context/test_request_assembly.py)。

### 定时任务状态与结果

| 下游需要 | 当前读法 | 用到的关联字段 |
| --- | --- | --- |
| 这条规则固定在哪 | 使用登记返回的 `ScheduledTask`。 | `task_id`、`agent_id`、`session_id`、`anchor_branch_id`、`anchor_node_id` |
| 规则已投递过几次 | 调 `MessageManager.list_scheduled_runs(task_id)`，按计划时间返回 `ScheduledRun`。 | `scheduled_at`、`message_id`、`session_id`。每次运行的 `branch_id == message_id`。 |
| 这次投递是否完成 | 调 `MessageManager.get_deliveries(message_id)`，读 `state`、`error`、`blocked_reason`，以及执行产生的节点 ID。 | `delivery_id`、`consumed_node_id`、`result_node_id` |
| 这次任务说了什么、模型看到什么 | 用任务的 Agent、`session_id`、本次运行的 `branch_id` 读取链历史，再按节点读消息或信封。 | 分支 ID → 节点 ID → `messages_delta` / `metadata.request_envelope` |

Subject 项目部署中，定时规则、执行与投递记录以及链节点都由 Core 持久化到项目 `db/action-chains.sqlite3`。下游读现有接口即可做展示或诊断，沿用现有的项目和 Agent 归属校验。实时审批交互走原有 HITL 事件，信封记录模型请求当时的视图。参见 [项目库路径](../ghrah-subject/src/ghrah/subject/project/paths.py)、[消息与投递模型](../ghrah-core/src/ghrah/communication/storage.py)。

## 6. 联调验收

| 场景 | 预期结果 |
| --- | --- |
| 同模板创建两个 Agent，向其中一个发消息并让它调用工具。 | 当轮首个请求携带开轮时间。工具回传后阶段更新，轮次号不递增。另一个 Agent 独立计数。 |
| 修改技能绑定或开启渐进发现，再发请求。 | 已绑定目录和未绑定提示按当前授权刷新，工具面版本不变时不重复发送发现指引。 |
| 降低注入预算后发消息。 | 本轮输入仍在，信封能指出逐出的注入项。 |
| 在 `N2` 创建任务，主分支继续到 `N4`。 | 到点后从 `N2` 开任务分支，主分支仍在 `N4`。查询这次运行可定位任务节点及其请求信封。 |

可执行的定向回归命令如下。

```powershell
uv run pytest -q ghrah-core/tests/context/test_request_assembly.py ghrah-core/tests/agents/test_agent_loop.py ghrah-core/tests/communication/test_message_sessions.py ghrah-core/tests/ability/surface/test_skill_injection.py ghrah-subject/tests/test_agent_template_render.py
```

### 已验证结果

- **真实模型联调。** 从运行中的 Subject 通过 `get_chain_history` 读回 3 次 DeepSeek 请求，全部通过信封摘要校验。同一用户轮的首次请求包含开轮时间和轮次号，工具返回后的请求沿用轮次号并更新阶段。
- **Core 定时任务。** 通过 `CoreUnit.schedule_task()` 在隔离环境登记，验证空闲 Agent 到点执行、保留登记时的历史节点、主分支位置不变、任务分支生成请求信封。
- **自动化回归。** 上面的定向套件 142 项通过。两组扩展 Python 回归分别为 700 项通过与 558 项通过、2 项跳过，范围有重叠。前端测试、类型检查、Lint 和协议生成一致性检查通过。七包全量在 Windows 收集阶段受 `ghrah-kernel` 的 `fcntl` 依赖阻塞。
