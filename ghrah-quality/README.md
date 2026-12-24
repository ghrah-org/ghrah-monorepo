# ghrah-quality

能力包/技能质检的独立服务。本包恢复 `origin/main` 中原本位于 `ghrah-subject` 的
“能力包/技能质检”实现，保留原始模块路径、HTTP 契约、提示词、工具集与报告语义，只做
v0.3 平台依赖的最小适配。

## 恢复范围与目录

发行包 `ghrah-quality` 的 wheel 以 `src/ghrah` 为包根，与 `ghrah-core` 共享隐式
namespace `ghrah`：

- `src/ghrah/subject/quality/**`：原 `ghrah.subject.quality` 后端（`router`、`service`、
  `runner`、`store`、`facts`、`report`、`verdict`、`checks`、`task`、`engine/**`、
  `worker`）。
- `src/ghrah/protocol/quality_control.py`：原协议枚举与线模型（`CheckState`、
  `ItemStatus`、`Severity`、`Verdict`、`Coverage` 等）。
- `tests/quality/**`：迁自原 `ghrah-subject/tests/quality` 的测试，以及 v0.3 适配层
  的新增测试。

v0.3 适配/新增模块：

| 模块 | 职责 |
| --- | --- |
| `engine/chat.py` | 兼容旧 `ghrah.chat.message` 的轻量 `ChatMessage`/内容块、`LLMResponse`、`ChatFormat` 接口 |
| `engine/openai.py`、`openai_wire.py`、`openai_parse.py` | 真实 OpenAI 兼容客户端（`httpx.AsyncClient`）：Chat Completions 与 Responses 两种 wire 格式、工具 schema、token 用量、错误与取消 |
| `engine/bridge.py` | 把 `agentconf` 解析出的模型端点转成 `OpenAIChatClient` |
| `service_config.py`、`service_engine.py` | 配置数据类、只读 `agentconf` 端点发现、默认/显式端点解析与引擎装配 |
| `app.py` | 独立 FastAPI 应用工厂 `create_app`（挂载原路由器、可选 CORS、lifespan 内 `aclose`） |
| `__main__.py` | `python -m ghrah.subject.quality` HTTP 入口 |
| `paths.py` | 原 `ghrah.ability.paths.is_subpath` 的本地忠实兼容（`resolve` + `is_relative_to`） |

旧平台的 `ghrah.chat.*`、`ghrah.llm.*`、`ghrah.ability.paths` 在当前工作区不存在；
原代码用到的 Ability 包解析工具改从 `ghrah-core` 的
`ghrah.legacy.ability.package.*` 读取（`collect_files`、`tree_digest`、`load_yaml`、
`PathRuleError`、`ManifestValidationError` 等）。质检**不调用** v0.3 Kernel Authority /
ModelGateway，也不是某个 Kernel 的 provider；它是独立的 FastAPI 服务。

## 运行

所有命令在仓库根执行（Python 3.15，依赖由仓库根 `uv` 环境提供）：

```sh
# 独立 HTTP 服务（默认 127.0.0.1:8765）
uv run python -m ghrah.subject.quality \
  --root /absolute/path/to/quality-data \
  --agentconf-db /absolute/path/to/agentconf.sqlite \
  --model-endpoint primary

# 独立执行进程：扫描并接管遗留/中断任务
uv run python -m ghrah.subject.quality.worker \
  --root /absolute/path/to/quality-data \
  --agentconf-db /absolute/path/to/agentconf.sqlite \
  --model-endpoint primary \
  --interval 5
```

`--root` 对 HTTP 服务可省略（默认 `~/.ghrah/workbench/data/quality`，可用
`GHRAH_QUALITY_ROOT` 覆盖）；worker 要求显式绝对路径且必须与创建任务时使用的 root
一致。`worker --once` 只扫描一次；`--no-resume-interrupted` 不接管优雅关闭留下的
`interrupted` 任务。

HTTP 服务配置来源（命令行参数优先于环境变量）：

| 环境变量 | 含义 | 默认 |
| --- | --- | --- |
| `GHRAH_QUALITY_ROOT` | 任务存储根目录 | `~/.ghrah/workbench/data/quality` |
| `GHRAH_QUALITY_MODEL_ENDPOINT` | 默认模型端点名 | 不设，交给 agentconf 自动发现 |
| `GHRAH_QUALITY_AGENTCONF_DB` | agentconf SQLite 受信配置库路径 | 不设，使用 agentconf 默认位置 |
| `GHRAH_QUALITY_HOST` | HTTP 监听地址 | `127.0.0.1` |
| `GHRAH_QUALITY_PORT` | HTTP 监听端口 | `8765` |
| `GHRAH_QUALITY_CORS_ORIGINS` | 逗号分隔的允许跨域来源 | 不启用 CORS |

独立服务默认没有鉴权 cookie/token；默认只监听回环地址，对外暴露时请置于受信反向
代理/内网边界之后。需要自定义 ASGI 集成时可直接使用
`ghrah.subject.quality.app:create_app`：

```python
from ghrah.subject.quality.app import create_app

app = create_app()  # 或 create_app(service=..., config=..., ability_roots=..., cors_origins=...)
```

`create_app` 的 lifespan 退出时会调用 `await service.aclose()`（注入的服务同样由应用
关闭）。用 `TestClient(app)` 验证时请使用 `with` 上下文触发 lifespan。

### HTTP 接口

原路由器挂载在 `/api/v1/quality`，请求/响应模型（`extra="forbid"`）、状态码与错误体
`{"detail": {"code": ..., "detail": ...}}` 保持原实现：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/v1/quality/config` | 当前任务库根目录与恢复重试上限 |
| `GET /api/v1/quality/tasks` | 列出任务（`limit`/`cursor`/`root`/`project_id`，创建时间降序） |
| `POST /api/v1/quality/tasks` | 创建检查任务（201）；`package` 与 `ability` 二选一，支持 `skill`、`project_id`、`model_endpoint`、预算覆盖、`auto_start` |
| `GET /api/v1/quality/tasks/{check_id}` | 任务状态、进度与摘要 |
| `POST /api/v1/quality/tasks/{check_id}/start` | 启动未开始/待恢复任务（202） |
| `POST /api/v1/quality/tasks/{check_id}/cancel` | 取消任务（202；已终态返回冲突） |
| `GET /api/v1/quality/tasks/{check_id}/report` | 获取完整报告（未完成返回冲突） |

示例：

```sh
curl -X POST http://127.0.0.1:8765/api/v1/quality/tasks \
  -H 'Content-Type: application/json' \
  -d '{"package": "/absolute/path/to/package", "auto_start": true}'
```

## 前端质检工作台

`web/` 是 `origin/main` 中质检工作台（原 `ghrah-observer-webui` 的
`quality-panel`、`quality-report`、`quality-dialog`、`quality-stepper`、API helper、
中英文 locale 与样式）的严格 TypeScript 移植。它不再使用旧 dashboard 的 Pinia/i18n
单例，而由工作台控制器持有任务、过滤、选择、对话框、轮询与报告状态：

- 列表与过滤：`all` / `pending` / `active` / `done` / `abnormal`，项目内按创建时间倒序；
- 创建：模型端点下拉、按 ability 分组展开并搜索 skill、默认
  `max_turns=12` / `max_tool_calls=40` / `auto_start`，目录不可用时保留真实错误并允许手填；
- 任务：启动未开始任务、重试失败任务（复用 `/start`）、取消、六阶段 stepper、
  状态轮询、终态后获取并展示原报告结构；
- 默认中文，可切英文；挂载时注入作用域隔离在 `.ghrah-quality-root` 的样式。

```sh
pnpm --dir ghrah-quality/web build       # tsc + esbuild → dist/quality.js，共享 /shell/vue.js
pnpm --dir ghrah-quality/web typecheck
pnpm --dir ghrah-quality/web test:unit   # 46 项
```

`dist/quality.js` 是可由 Observer 能力坞或独立引导页加载的 ES 模块，导出
`QualityContribution`、`QualityView`、`QualityIcon` 和工作台/样式创建函数。嵌入
Observer 时通过 `host.request` 访问同源 `/api/v1/quality`、`/api/v1/agentconf/endpoints`
与 `/api/v1/ability-package-groups`；独立部署可在加载前设置
`window.__GHRAH_QUALITY_CONFIG__ = { apiBaseUrl, catalogUrl?, endpoints?, skills?, locale? }`
或使用查询参数 `?quality-api=`、`?quality-catalog=`、`?quality-locale=`（查询参数优先于
组件 `config`，再优先于全局配置）。未配置真实目录服务时，前端的 endpoints/skills 请求
失败会显示真实错误并进入手填，不会生成假选项。此工作台不自动注册进当前发行版；发行版
清单也不包含先前实验性的 `ghrah-quality` 服务、`quality-web` 构件、访问规则或数据投影。

## 真实模型桥接

`AgentCheckEngine` 保留原 agent loop、提示词、工具集、提交校验和预算；模型调用通过
`ChatFormat` 抽象注入。生产路径**不会**降级成假模型：`FakeEngine` 仅用于测试注入
（`service`/`worker` 的 `engine_factory`），默认装配始终是真实 `AgentCheckEngine`。

端点解析顺序（`service` 原职责）：

1. 任务创建时的 `model_endpoint`；
2. 服务配置的 `default_model_endpoint`（命令行/环境变量）；
3. agentconf 中**唯一**支持 function calling 的 `llm` 端点（按名字排序后必须恰好一个）；
   没有候选或多个候选都会明确失败，要求显式指定。

选定名字后从 agentconf（只读 SQLite）解析端点，再按
`connection.api_format` 建客户端：

- `openai.chat_completions`：`POST {base_url}/chat/completions`，OpenAI `tools` /
  `tool_choice: "auto"` / `stream: false`，解析 `choices[0].message.tool_calls` 与
  `usage.prompt_tokens/completion_tokens`。
- `openai.responses`：`POST {base_url}/responses`，工具为扁平 function schema；解析
  `output` 中的 `reasoning`、`message`、`function_call` 项。同一轮响应的原始输出项
  （含不透明推理/加密内容）保存在 `response_metadata.responses_output`，下一轮按原样
  回放进 `input`，工具结果作为 `function_call_output`。
- 其他格式（如供应商私有 wire）不会悄悄换成 Chat Completions，而是在创建适配器时
  以 `QualityUnavailableError` 失败；任务不会被伪造结论。

认证与连接选项：`connection.api_key` 非空时发送 `Authorization: Bearer ...`；
`connection.connection_options` 中的 `headers` / `extra_headers` 合并进请求头，其余
选项（代理、mTLS、自定义签名等）当前**不支持**。`agentconf` 0.4.0 的秘密值以 Python
字典字面量保存，`bridge.endpoint_options` 兼容 Python 字面量与标准 JSON。

单次模型请求超时取检查的 `timeout_s`；HTTP >= 400、非 JSON 响应、响应内 `error`
字段、连接层 `httpx.HTTPError` 都转成 `QualityEngineError` 并直接失败，不重试；
外部取消 `asyncio.CancelledError` 穿透引擎和客户端，不吞成失败结论。每次生成使用
短生命周期 `httpx.AsyncClient`，不跨任务持有连接。

已知局限：

- 仅支持 OpenAI 兼容的两种 wire 格式；原生 Anthropic/Gemini 等需由上游提供 OpenAI
  兼容网关或另行实现 `ChatFormat`。
- 非流式；不支持多模态输入、结构化输出 `response_format`、服务端工具。
- 不读取旧平台 `LLMFactory`/`agentconf` 进程内单例；每次解析/创建都新建只读连接或
  客户端。`agentconf` 不可用、端点缺失或格式不支持都会明确报错。
- 显式端点选择不做 tool-capable 过滤（与原职责一致：显式指定即信任调用方）；只有
  自动发现阶段过滤 `supports_function_calling`。

## 原始语义不变量

- 六项 `S1/S2/S3/S4/S6/S7` 为 advisory 检查项，评级 `S1–S4` 等 rubric 文案、严重级、
  提示词与工具说明均保持原实现；S5 与 `O1–O4` 为 reserved 占位，不伪造执行。
- 报告 `reproducible: false`；`verdict` 仅 `pass` / `pass_with_warn`；`skip` 属于
  `unresolved` 而非通过；没有确定性硬拒规则、人工审批闸门或冻结证据。
- 引擎可按 `engine_factory` 替换（测试/宿主注入）；生产默认真实 agent。

## 迁移边界

- 独立 `create_app()` 未传 `project_store` 时不校验 `project_id` 归属，与原路由未装配
  Project 存储时的行为一致；需要归属校验的宿主请直接挂载原 `create_router` 并传入
  真实 `project_store`，或向 `create_app(project_store=...)` 注入。
- 未恢复旧平台的 Observer 进程内装配或旧 `agentconf` 单例；前端作为独立工作台模块
  提供，不随旧 dashboard 的 Pinia/i18n 单例一起打包。
- `project_id` 之外的权限/租户隔离、限流、审计和持久化备份不在本包范围。
- 原代码按工作区物理行数预算拆分（`store.py` → `store_schema/store_tasks/
  store_reports/store_recovery`；`service.py` → `service_config/service_engine/
  service_recovery`；`facts.py` → `facts_models`；`models.py` → `models_enums`；
  `engine/agent.py` → `submission`；`engine/openai.py` → `openai_wire/openai_parse`），
  均为行为等价的移动/拆分，没有删减逻辑。

## 测试

```sh
uv run pytest ghrah-quality -q -W error -o faulthandler_timeout=30
uv run ruff check ghrah-quality/src ghrah-quality/tests
uv run ruff format --check ghrah-quality/src ghrah-quality/tests
uv run python ghrah-kernel/tools/check_file_lengths.py ghrah-quality
pnpm --dir ghrah-quality/web build
pnpm --dir ghrah-quality/web test:unit
```

测试包含：原 `tests/quality` 迁入的 rubric/facts/locate/report/store/service/router/
worker/引擎覆盖；`test_app.py` 对完整 HTTP 生命周期、错误体、CORS 与 lifespan 的
`TestClient` 覆盖；`test_agentconf_bridge.py` 用真实临时 agentconf SQLite 验证端点
发现、解析与请求线格式；`test_openai_agent_loop.py` 用真实 `AgentCheckEngine` +
真实 `OpenAIChatClient` + `httpx.MockTransport` 验证 Chat/Responses 工具循环、token
累计、HTTP/连接错误与取消传播。
