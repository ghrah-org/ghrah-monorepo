# Evolution 与 Quality 重构目标与实施指导

> 性质：面向后续重构实施者与模型的**目标形态声明和实施指导**。本文回答“最终要长成什么样、每一层按什么规则实现”，不是现状快照，也不表示现在立即开工。
>
> 规范关系：[Evolution 与 Quality 重构原则](evolution-quality-refactor-principles.md) 是已确认的上位约束。本文把原则展开为可执行的目标结构；两者冲突时以原则为准。现有代码、README 与 `dev-docs/` 只用于了解现状和兼容基线，不作为目标形态的依据。

## 1. 适用范围

- 本文适用于 `ghrah-evolution` 与 `ghrah-quality` 的边界重构、目标结构设计、实现与评审。
- 重构的是模块外边界与内部分工：契约、路由、门面、应用服务，以及它们和领域实现、外部资源之间的接缝。现有流水线、评测算法、检查提示词、表结构等业务内脏只决定“放在哪个边界后面”，不在本文中重写其业务逻辑。
- 两个模块**各自持有**自己的边界层。Core 只提供概念和语义参考；不 import Core 的路由/门面内部实现，不新增跨模块的公共运行时或开发套件包，不修改现有公共骨架。
- 对外通信格式冻结。动作名、请求/响应字段、别名与空值语义、effect 值、错误码及既有兼容行为，都以当前已确立的契约为准。各模块保留自己的错误码风格，不为了像 Core 而统一成同一套码。
- Quality 的物理命名空间与旧入口收尾按原则 R13 单独、逐步处理。本文的层目录可以随现有包整体落位，不要求先改顶层包名。

## 2. 最终形态

### 2.1 逻辑分层与调用流

```text
   Provider 适配器                  HTTP 适配器
   （Kernel 受管入口）              （同源/独立 HTTP 入口）
             \                           /
              \                         /
               v                       v
   路由层：动作身份、类型化解码、显式路由表、只读分派、结果编码
                              |
                              v
   门面层：按能力分组的薄转调，归一为带类型的 ActionOutcome
                              |
                              v
   服务层：按业务能力组织的用例、状态机、事务与副作用判定
                              |
                              v
   领域与现有实现：流水线、判定、检查引擎、评测、任务模型
                              |
                              v 通过抽象端口调用
   端口 Ports  <----实现----  适配器 Adapters
                            （SQLite、文件系统、Caller、模型端点等）
```

- 请求运行时的走向是：传输适配器 → Dispatcher → 门面 → 应用服务 → 领域对象/端口 → 适配器。
- 源码依赖方向是：外层依赖内层；适配器依赖端口；领域和应用服务不依赖传输与具体适配器。只有装配根可以同时认识接口和实现。
- 只有一条动作实现链。Provider、HTTP 以及后台执行都必须进入同一组用例；它们之间是传输或驱动方式不同，不是两套业务实现。

### 2.2 目标目录骨架

文件名可以按模块现状合并或调整，**层职责、依赖方向和所有权是约束**。Quality 的根包路径暂写为现有位置。

```text
ghrah-evolution/src/ghrah_evolution/
├── routing/                 # 动作、路由、分派、编解码、错误与契约校验
├── entity/                  # 逐动作 DTO 与 VO；可按能力拆文件
├── facades/                 # 按能力分组的薄门面类
├── service/                 # 按业务能力拆分的应用服务（用例层）
├── ports/                   # 仓储、外部数据、执行器、模型等 Protocol
├── adapters/                # SQLite、Subject Caller、模型、文件系统、执行器适配
├── bootstrap.py             # 唯一装配根：构造对象图、持有运行时资源
├── provider.py              # Kernel Provider 传输适配器
├── transport/http/          # HTTP 适配器：app、router、状态码/错误转换
├── core/                    # 现有领域与流水线实现，留在内层
└── worker.py                # 后台执行适配器，由装配根显式拥有

ghrah-quality/src/ghrah/subject/quality/   # 根包迁移另行决定
├── routing/
├── entity/
├── facades/
├── service/
├── ports/
├── adapters/
├── bootstrap.py
├── provider.py
├── transport/http/          # 现有 FastAPI 能力收拢为薄传输层
├── engine/ · checks.py · runner.py · verdict.py 等   # 现有领域/引擎实现
└── worker.py                # 若保留独立进程，只作为同一用例的驱动适配器
```

不再保留 `routing.py` 的两份复制壳作为最终形态；替代它的是两个模块各自完整、可测试的 `routing/` 层。也不把 `EvolutionService` 或 Quality 的若干 Mixin 当作最终服务层形态。

## 3. 分层职责与实现规则

### 3.1 契约层：动作、DTO、VO、错误与结果

契约对象是模块自己的中性类型，放在 `entity/` 与 `routing/`，不继承 Core 类，不依赖 FastAPI、Kernel 或数据库。

| 对象 | 必须做到 | 不得出现 |
|---|---|---|
| `Action` | 一个 `StrEnum` 是模块业务动作名的唯一清单，枚举值就是线上动作名 | 路由、清单、前端之外再维护多份可漂移的字符串表 |
| 输入 DTO | 每个动作一个专属类型；字段有完整类型、默认值和取值范围 | 多个动作共用含义模糊的 `EmptyInput`/`dict[str, Any]` 后靠分支猜形状 |
| 输出 VO | 每个动作一个专属公开结果类型，只含公开字段；嵌套结果也有类型 | 直接返回 sqlite 行、ORM 对象、内部任务记录或未建模的裸 `dict`/`list` |
| 错误 | 模块内聚的错误族，带稳定 `code`、消息和必要的语义信息 | 服务层抛 `HTTPException`，或把 `KeyError`/`OperationalError` 原样漏给传输层 |
| 结果 | `ActionOutcome(value=<VO>, effect=<实际效果>)`，例如 `NO_EFFECT` 或 `EFFECT_OCCURRED` | 路由表统一写死 effect，或请求失败仍报告发生了变更 |

实现要点：

1. **DTO 校验入站形状。** 未知字段拒绝、缺必填拒绝、类型严格（`bool` 不当整数），并按声明处理枚举、字面量、嵌套 DTO、列表/元组。业务前置条件不在 DTO 中判定。  
2. **VO 固定出站形状。** 用“动作 → VO 类型”的显式注册表查唯一输出类型；编码器把 VO 转成与今天完全一致的 wire 对象。Pydantic 视图可以继续作为 VO 的实现或线格式载体，但必须只有一处转换口径；不要再出现 HTTP 与 Provider 各自 `model_dump`。  
3. **效果由用例结果决定。** 真正改变了状态才返回 `EFFECT_OCCURRED`；只读、重放、无变化返回 `NO_EFFECT`。现有动作的可观察 effect 值先由契约测试锁定；若历史行为与“实际效果”不一致，应先作为契约差异确认，不能在重构中顺手改变。  
4. **错误在边界映射。** 领域/应用层只抛本模块的类型化错误。Provider 适配器映射为 `ProviderFault(code, message, effect)`；HTTP 适配器映射为既有状态码与错误体。未知内部异常由边界记录并转为模块既定的内部错误码，不返回堆栈。  
5. **契约声明可校验。** `Action`、运行时 `SCHEMES`、服务清单 TOML 的模块动作集合与顺序、路由表、`VO_TYPES` 必须容易互相核对。`lifecycle.publish_ui` 属于宿主生命周期能力，不伪装成业务门面动作。装配时校验运行时声明并拒绝缺路由、多路由、未知动作、重复 VO；清单守卫测试校验 TOML 与运行时声明一致。

### 3.2 路由层：显式表加只读分派

路由层只做四件事：解析动作、按动作查表、严格解码入参、调用门面并校验/编码结果。

```python
# 形状示意：模块自己的类型，不复制 Core 的私有依赖
class Action(StrEnum):
    CONFIG_GET = "config_get"
    TASKS_LIST = "tasks_list"
    # ...其余动作以既有清单为准

@dataclass(frozen=True, slots=True)
class TasksListInput:
    limit: int = 50
    cursor: str | None = None
    # ...其余字段按既有 wire 契约建模

@dataclass(frozen=True, slots=True)
class TasksListVO:
    items: tuple[TaskSummaryVO, ...]
    next_cursor: str | None
    has_more: bool

Effect = Literal["NO_EFFECT", "EFFECT_OCCURRED"]  # 取值以已确立的协议为准

@dataclass(frozen=True, slots=True)
class ActionOutcome:
    value: Any                 # 门面填入本动作的 VO；编码器校验并转为 wire 对象
    effect: Effect = "NO_EFFECT"

@dataclass(frozen=True, slots=True)
class RouteSpec:
    action: Action
    input_type: type[Any]
    handler: Callable[[CallContext, Any], Awaitable[ActionOutcome]]

class Dispatcher:
    def __init__(self, routes: Mapping[Action, RouteSpec]) -> None: ...

    async def dispatch(
        self, action: str | Action, context: CallContext, arguments: object
    ) -> ActionOutcome:
        spec = self._lookup(action)
        payload = decode_input(spec.input_type, arguments)
        outcome = await spec.handler(context, payload)
        return encode_outcome(spec.action, outcome)
```

硬约束：

- 门面 `routes()` 为**每一个动作**显式写出 `RouteSpec(Action.X, XInput, self.x)`；即使多个动作共用一个内部用例，也逐行列清。禁止反射扫描、`getattr(service, action)`、正则通配、运行期注册或改绑。  
- 装配时由 `build_routes` 收集并冻结为只读映射；运行期只做一次按动作查表。未知动作和合法但未注册动作分别报稳定的路由错误。  
- 只有一条异步分派路径供 Provider、HTTP 使用；不要复制 Core 为同步共享内存准备的第二条入口，除非本模块出现真实调用方。  
- 解码器必须覆盖 DTO 实际使用的类型组合，不能长期停留在“只支持几种单层字段”的最小实现。每个 DTO 都通过相同解码/编码往返测试。  
- 路由层不认识 SQLite、FastAPI、Kernel `ProviderResult` 或具体服务实例；它只认识表、调用上下文、DTO、VO、门面协议与模块错误。

### 3.3 门面层：薄、逐动作、可组合

门面是按业务能力分组的类，例如配置门面、任务门面；每个类构造时注入它需要的应用服务或窄接口，`routes()` 返回自己负责的路由行。

门面方法允许做：提取 `CallContext`、做很薄的入口权限检查、把已经解码的 DTO 转成用例参数、调用**一个**应用服务用例、把返回结果归一为 `ActionOutcome`。

门面方法禁止做：SQL/文件/网络访问、任务状态迁移、幂等或事务实现、启动线程或子进程、实例化引擎或模型客户端、拼装多步业务流程。只要一段代码需要知道“当前任务是什么状态、下一步该改哪个字段”，它就在服务层，不在门面。

```python
class TaskFacade:
    def __init__(self, queries: TaskQueryService, commands: TaskLifecycleService) -> None: ...

    def routes(self) -> tuple[RouteSpec, ...]:
        return (
            RouteSpec(Action.TASKS_LIST, TasksListInput, self.list_tasks),
            RouteSpec(Action.TASK_START, TaskIdInput, self.start_task),
            # 每个动作一行
        )

    async def list_tasks(self, context: CallContext, arguments: TasksListInput) -> ActionOutcome:
        result = await self._queries.list_tasks(arguments.limit, arguments.cursor)
        return ActionOutcome(result, "NO_EFFECT")
```

门面不接收 `Request`、`ProviderContext` 或原始 `dict` 作为业务参数；这些对象由传输适配器转换成中性的 `CallContext` 与 DTO。不要保留 Core 式“兼容旧服务信封”的适配逻辑；E/Q 的新门面直接返回类型化结果。

### 3.4 服务层：用例与状态权威

服务层按业务能力划分，不按传输入口划分，也不按每个动作机械建一个类。一个能力可以有很多查询方法，也可以只有一两个状态迁移方法；关键是每个类围绕一组高内聚用例。

- **服务是业务判定的唯一权威。** 任务/检查的状态机、前置条件、归属校验、幂等去重、事务边界、CAS/租约、取消与恢复后的合法迁移，全部在服务层或它委托的领域对象中判定。门面、HTTP 路由、Provider 回调和 worker 不复制这些规则。  
- **服务不依赖传输。** 应用服务不 import FastAPI、Kernel Provider、aiohttp 或 `ProviderFault`/`ProviderResult`；不接收 `Request`，不产生 HTTP 状态码。它们接收领域参数或 DTO，返回应用结果、VO 或 `ActionOutcome`。  
- **服务不直接拥有基础设施。** 服务依赖 `ports/` 中的窄 Protocol，由构造器注入实现；不自行打开 SQLite、读 AgentConf 库、创建模型客户端、启动线程或扫描文件系统。  
- **短请求不等待重活。** `start`/`create` 等用例在同一事务内校验、写任务与意图并确定执行者，然后立即返回句柄/状态。长流水线、模型调用、工具执行属于执行器/worker，不阻塞请求；它们完成后通过服务方法提交结果，而不是绕过服务改表。  
- **服务返回类型化结果。** 不把 SQL 行、内部数据类或临时字典交给门面/HTTP 任意序列化；需要对外字段时由应用结果/领域模型显式映射到 VO。  
- **行为靠注入可测。** 每个用例在构造时可注入假仓储、假执行器、假模型/时钟，使状态迁移与失败路径无需真实数据库或模型即可测试。

### 3.5 领域、端口与适配器

- **领域与现有引擎是内脏。** Evolution 的流水线、判定、提示契约、采集与发布逻辑，Quality 的检查引擎、工具、报告与判定逻辑继续按各自领域演化。边界重构先给它们明确的调用入口和依赖出口，不要求把算法改成同一种风格。  
- **端口由内层定义。** `ports/` 的 Protocol 使用内层领域类型或中性 DTO，按用例需要设计窄接口，例如任务仓储、执行器、轨迹来源、模型端点目录、聊天模型/引擎工厂、制品安装器。不要做一个包罗万象的 `Gateway`。  
- **适配器承担所有具体机制。** SQL、事务、迁移、CAS/心跳、文件与产物、AgentConf 端点发现、Kernel Caller 通信、模型 SDK、线程池等只存在于 `adapters/`。底层异常在适配器内转为模块错误或端口约定错误。  
- **外部资源只有一个所有者。** Evolution/Quality 各自的 SQLite、任务、候选与判定数据由自己的仓储/服务写；其他组件的事实只经公开受权动作/端口获取或提交，不直接读对方库或 import 对方内部模块。  
- **端口不改变调用方向。** 应用服务只调用端口；适配器实现端口并在装配根注入。领域对象不得 import 服务、门面、路由或传输层。

两个模块的落位如下，类名可以按实现微调，职责切分应保留：

| 能力 | Evolution 目标落位 | Quality 目标落位 |
|---|---|---|
| 配置查询 | 配置门面 + 配置查询用例 + 运行时配置对象 | 配置门面 + 配置查询用例；去掉只能在 HTTP 语境理解的配置归属 |
| 查询类动作 | 任务门面 → 任务查询服务（列表、详情、视图）；轨迹目录服务；模型目录服务 | 任务门面 → 检查查询服务（配置、列表、详情、报告） |
| 写动作与生命周期 | 任务门面 → 任务创建/生命周期服务：创建、认领、开始、重试、取消、采纳、回滚；状态与幂等只权威在这里 | 任务门面 → 检查生命周期服务：创建、启动、取消；状态、预算、恢复与租约只权威在这里 |
| 持久化 | `TaskRepository` 等端口，SQLite 适配器包住现有任务 Store | `CheckRepository` 等端口，SQLite 适配器包住现有 Check Store |
| 执行引擎 | `TaskExecutor`/执行队列端口；worker 与现有 `_run_sync` 流水线、judges、安装动作成为执行器侧的适配/领域实现 | `CheckEngine` 端口；现有 Engine/LLM/工具/runner 作为适配实现，由注入的工厂创建 |
| 外部数据与模型 | 轨迹经 Subject Caller 适配器（现有 `TrajectoryInterface` 可归位）；模型端点经公开端口/适配器，退出对 AgentConf 库的直接读取 | 模型端点发现经公开端口/适配器，退出对 AgentConf 库的直接读取；文件/能力包定位收进适配器 |
| 后台执行 | 装配根显式拥有一个执行者；合并服务内 `_jobs` 与 `EvolutionWorker` 两套调度为一条认领/执行/恢复路径 | 装配根显式拥有 worker/后台任务；去掉以多个 Mixin 拼装服务职责的最终形态，改用组合与注入的协作者 |
| 传输 | Provider 与 HTTP 都映射到同一 Dispatcher；SSE/下载等 HTTP 特长也调用同一查询/应用服务，不直接查库 | Provider 与当前 FastAPI 都映射到同一 Dispatcher；独立 app/CLI 只保留配置与生命周期包装 |

Quality 的 `payloads.py`/协议视图应收敛为契约 VO 与唯一编码器，不能 HTTP 一套转换、Provider 另一套转换。Evolution 的 HTTP-only 能力也要从“旁路直接操作 store/service 内部”收成薄传输方法。当前两块双轨中若存在业务差异（例如能力包搜索根、项目校验、错误映射不同），先判定它是传输差异还是无意漂移，再统一到同一个用例；不能把两套分支都搬进新层。

### 3.6 启动装配与传输适配器

- **`bootstrap` 是唯一装配根。** 它读取已注入的配置，构造具体仓储/适配器/服务/门面/Dispatcher/执行者，返回一个显式运行时。对象图只构造一次；Provider 与 HTTP 从同一装配入口取得同一个动作核心。具体数据库路径、环境变量、模型客户端只在这里或适配器初始化处出现。  
- **资源归属清晰。** 运行时拥有数据库、HTTP 客户端、线程/任务、worker；启动顺序与关闭顺序由它管理，关闭幂等。重活执行者在 `start` 后由拥有者 `finally stop`/`aclose`，启动失败也清理已分配资源。服务不保存一堆需要额外收尾的裸协程。  
- **Provider 只是协议适配器。** 它把 Kernel 调用上下文映射为中性 `CallContext`，调用 Dispatcher，把 `ActionOutcome` 转成 `ProviderResult`，把模块错误转成 `ProviderFault`。打开资源的授权与动作可见性按 Kernel 约定在适配器处理；不得把 Provider 对象传进门面或服务。  
- **HTTP 只是协议适配器。** 入站请求经传输层解码后同样调用 Dispatcher；响应编码与错误状态码映射只在此层。路由函数不写 SQL、不管理状态机、不启动长任务、不持有业务状态。当前 FastAPI 应用和独立/嵌入两种运行方式只改变配置来源与生命周期宿主，不改变动作实现。  
- **跨组件访问遵守前后端边界。** 组件前端需要使用其他组件的能力时，由前端直接 HTTP 调用对方暴露的接口；本组件后端只提供并管理自己的数据与能力，不提供代理、转发、聚合其他组件能力的后端接口。后端在自己的用例中确需依赖其他权威时，经注入的端口/适配器走受权动作，例如 Evolution 经 Subject Caller 解析轨迹；这条后端依赖不能被包装成给前端使用的通用代理。Evolution 后端不保留 Core 能力目录的查询/转发动作，前端需要时按 R14 直接访问 Core。  
- **传输适配器不得复制业务规则。** 权限、状态校验、幂等、资源定位放在服务/领域或注入端口里；只有 HTTP 状态码、内容类型、SSE/下载编码等纯传输语义留在 HTTP 层。Provider 与 HTTP 的成功业务结果、effect、业务错误码应对同一输入一致。

## 4. 实现顺序：按纵向切片收敛

以下是后续获得开工授权后的施工方法，不是现在执行的任务。每一步都保持现有 wire 行为并让相关测试保持通过；禁止一次性重写全部模块后再验证。

### 第 1 步：冻结现有行为契约

为每个已有动作建立契约矩阵与特征测试：合法/非法输入、未知字段、成功输出（字段名、别名、可选字段省略/空值）、effect、业务错误码与传输映射、状态变化、重复调用与恢复、授权可见性。分别覆盖 Provider 与 HTTP，并记录两者差异。

完成判据：每个动作都有一条可执行的契约用例；已知差异逐项标为“协议转换差异”或“需要统一的业务漂移”，后者在统一前先确认期望行为。不得用新目标去重写旧断言来让测试变绿。

### 第 2 步：先立模块自己的契约与路由骨架

在模块内建立 `Action`、逐动作 DTO/VO、`RouteSpec`、严格编解码器、`Dispatcher`、`ActionOutcome`、错误族与启动校验。先做契约/编解码与分派测试，再替换业务入口；不搬 Core 的 legacy 兼容代码。

完成判据：未知/缺字段/类型错误在进入门面前失败；每个已注册动作输出类型正确；清单、Scheme、路由、VO 任一不一致会被校验拒绝；不依赖数据库或 HTTP 即可测试路由。

### 第 3 步：选一个只读纵向切片打通

从一个小能力开始，例如 Quality 的配置/列表/详情或 Evolution 的配置/任务查询：DTO → 路由 → 门面 → 应用服务 → 端口/适配器 → VO 返回。把对应旧入口改为委托新 Dispatcher，运行新旧契约对照。然后再做写动作，先锁定状态机与副作用，再接 Post/Start/Cancel。

完成判据：同一动作从 Provider 与 HTTP 进入得到相同业务结果、effect 与错误码；门面中没有流程分支与 I/O；旧入口没有第二份实现。一个切片完成后按相同形状推进其余能力，不保留“临时新壳 + 永久旧服务”。

### 第 4 步：拆服务、反转依赖、收拢执行者

沿切片逐步把厚服务中的业务能力拆到 `service/`，把 SQL/文件/Caller/模型/线程与引擎创建移到端口后。先保留现有领域引擎函数与表，外包适配器；等边界稳定后再按领域需要优化内脏。Evolution 将服务内任务调度与 worker 合并为一条明确执行路径；Quality 将 Mixin 承担的职责改为注入协作者。长任务失败、取消、重启恢复由应用服务与执行器协议共同保证。

完成判据：应用服务和领域不 import 传输、Kernel Provider 类型、FastAPI、具体 SQLite/模型客户端；注入假端口即可覆盖主要用例；请求路径不等待长任务；停止运行时没有遗留协程或子进程。

### 第 5 步：收口双轨并清理

把剩余 Provider/HTTP 入口切换到同一 Dispatcher 与装配根，删除被替代的旧处理分支、重复解码/错误映射与无主 helper。保留必需 HTTP 传输和兼容行为，但只作为薄适配器存在。Quality 的物理命名空间迁移另行推进；在此之前新的层结构可以在现包内落位。

完成判据：全动作契约测试通过；Provider/HTTP 的共用实现可追踪到唯一门面行与唯一用例；后台任务只有明确的所有者；文档描述与实际入口一致。

## 5. 完成定义与评审红线

一个模块达到目标形态，必须同时满足：

- [ ] `Action`、清单 Scheme、路由表、`VO_TYPES` 由启动校验/守卫测试证明完备一致；新增动作必须同时补 DTO、VO、路由行、门面、用例与测试。  
- [ ] 每个动作恰好一条显式路由行；路由在装配时冻结，运行期只查表；无动态查找、反射或运行期改绑。  
- [ ] 每个动作有专属类型化 DTO 与 VO；严格解码、唯一编码；wire 字段、别名、空值和 effect 与冻结契约一致；错误码稳定映射。  
- [ ] effect 来自用例真实结果；状态机、事务、幂等、CAS、归属与业务前置条件只在应用服务/领域判定。  
- [ ] 门面只做上下文、转调与结果归一，不含 SQL、文件、网络、模型、线程或业务流程。  
- [ ] 服务不依赖传输与具体适配器；领域不依赖外层；SQL、文件系统、Caller、模型、时钟等全部经可注入端口/适配器。  
- [ ] Provider 与 HTTP 共用唯一 Dispatcher/装配根/用例；各自只做协议转换；不存在第二套业务路径。  
- [ ] 前端调用其他组件能力直接走对方 HTTP；本模块后端没有为前端代调或转发的接口；后端仅管理自己的数据，跨权威依赖经明确端口。  
- [ ] 长任务由显式拥有生命周期的执行者承担；服务重启可恢复，关闭清理完整，无孤儿任务。  
- [ ] 上述行为有对应自动测试；报告区分本次通过、既有红灯与未执行项，不把未经运行的验证写成已通过。

**常见偏离，评审时直接退回：**

| 偏离 | 纠正方向 |
|---|---|
| 把 Core 的 `RouteSpec`/`Dispatcher`/legacy 适配直接 import 或用脚本复制一套私有依赖 | 模块内实现小而完整的同语义层，只参考契约与依赖方向 |
| 门面里 `if mode == ...` 越写越长，甚至直接操作 store | 门面逐动作转调用例；分支与状态规则进应用服务/领域 |
| 服务里直接 `sqlite3.connect`、读 AgentConf、`asyncio.create_task` 跑长活，再给门面返回裸字典 | 仓储/模型/执行者做适配器；结果映射成 VO；执行者由装配根拥有 |
| HTTP 与 Provider 各留一套路由和 payload 转换，只把旧文件改名为 `facades.py` | 两条传输都调同一 Dispatcher；差异只留在传输协议层 |
| 后端加一个转发/聚合其他组件动作的接口供前端使用 | 前端直接 HTTP 调对方；本模块后端只保留自己的用例与数据 |
| 借边界重构重写流水线、检查提示词或改 wire | 先冻结行为，把现有内脏适配到端口后；业务/协议改动另立任务 |
