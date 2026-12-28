# ghrah-evolution

观察已登记的 Agent 执行轨迹，为所选能力的成员提炼可审核的修改建议，并按任务流水线完成候选生成与评测。建议是否采纳由人决定；模块不自动修改运行中的能力。

## 入口与运行形态

- **Kernel Provider**：`ghrah_evolution.provider` 按 `evolution.toml` 暴露 `ghrah.evolution/v1` 的 11 个动作（`config_get`、`catalog_trajectories`、`tasks_list`、`tasks_create`、`task_get`、`task_view_get`、`task_start`、`task_retry`、`task_adopt`、`task_rollback`、`task_cancel`）以及 `ghrah.service-lifecycle/v1` 的 `publish_ui`。方案动作顺序与 `evolution.toml` 一致，模块导入时校验动作、路由、输入模型与 VO 契约一致。
- **Observer 内嵌 HTTP**：`ghrah_evolution.app:create_app` 提供挂载在 `/api/v1/evolution` 的 FastAPI 应用，由 Observer 以同源方式嵌入；独立运行可用 `uv run uvicorn ghrah_evolution.app:create_app --factory --host 127.0.0.1 --port 8001`。HTTP 路由（config、trajectories、tasks、view、start/run/retry/cancel/adopt/rollback、events SSE、artifacts 404 占位）都是薄适配器，与 Provider 共用同一个运行时 `Dispatcher`。独立启动时没有内核 caller，轨迹目录查询会明确报错。
- 后台执行者：`EvolutionWorker` 驱动 `TaskExecutor`，`create`/`start`/`retry` 的作业统一走认领、执行、孤儿恢复一条路径；`GHRAH_EVOLUTION_WORKER_MODE=external` 时不随 app 启动后台循环。

## 分层

- `routing/`：`Action`、`RouteSpec`、显式且冻结的路由表、严格解码与编码、`ActionOutcome`（effect 来自真实用例结果）、路由契约校验。
- `entity/`：每个动作的输入 DTO 与输出 VO（全对象化），以及任务详情/视图/摘要的内部组装。
- `facades/`：按能力划分的配置、轨迹、任务门面，只声明路由行并调用用例。
- `service/`：配置、任务查询、轨迹目录、模型目录、任务创建/生命周期、执行器等用例。
- `ports/` 与 `adapters/`：任务仓储、执行器运行器、模型端点目录、轨迹数据源等端口，以及 SQLite、AgentConf、Subject Caller、流水线运行器等适配器。
- `bootstrap.py`：唯一装配根；构造对象图、冻结路由、校验契约、持有运行时资源。
- `core/`：原有演化领域与流水线实现。

旧的结构（`router.py`/`catalog.py`/`service.py` 等大一统模块、直读项目 SQLite 的轨迹扫描、散落的直读 AgentConf 函数）已删除；模型端点读取目前仍经 `AgentConfModelEndpointCatalog` 适配器直读 AgentConf SDK，行为保持不变，待有公开动作入口后再切换调用。Evolution 只把自身任务事实作为权威数据读写；跨组件数据通过公开动作访问，不做转发代理。

## 配置

常用环境变量见 `EvolutionConfig.from_env`：`GHRAH_EVOLUTION_ROOT`、`GHRAH_EVOLUTION_MODEL_ENDPOINT`、`GHRAH_EVOLUTION_MODE`、`GHRAH_EVOLUTION_API_TOKEN`、`GHRAH_EVOLUTION_PROJECTS_ROOT`、`GHRAH_EVOLUTION_INSTALL_ROOT`、`GHRAH_EVOLUTION_GATEWAY_DB`、`GHRAH_EVOLUTION_MODEL_CHAT_COMPLETIONS_URL`、`GHRAH_EVOLUTION_MODEL_NAME`、`GHRAH_EVOLUTION_MODEL_API_KEY_ENV`、`GHRAH_EVOLUTION_AGENTCONF_DB`。定向生成通过已有的 `ghrah-model-gateway` 完成。

## Web

`web/` 是原 Evolution 工作台的严格 TypeScript 迁移，构建入口为 `src/contribution.ts`，调用真实的 `/api/v1/evolution/*` 接口。它没有使用虚构的任务、证据或审批动作。

```sh
pnpm --filter @ghrah/evolution-web test:unit
pnpm --filter @ghrah/evolution-web build
```

## 测试

```sh
uv run pytest ghrah-evolution -q -W error -o faulthandler_timeout=30
```

- `tests/test_provider.py`：Provider 传输契约（动作顺序与 `evolution.toml` 一致、11 个动作的返回值/effect、参数错误映射）。
- `tests/test_evolution_router.py`：HTTP 契约（与 Provider 相同的动作语义、错误、ETag/304、SSE、artifacts 404 等）。
- `tests/test_routing.py`：路由表、严格解码、VO 契约与 effect 一致性。
- `tests/test_task_executor.py`、`tests/test_evolution_model_endpoints.py`、`tests/test_evolution_catalog.py`、`tests/test_evolution_ability.py`、`tests/test_trajectory_interface.py`：执行器生命周期、模型目录适配器、轨迹目录与能力核验。
- `tests/core/`：原有演化领域与流水线测试。

## 已知边界

- `rollback` 在当前 Core 没有卸载/版本回退接口时明确返回任务状态错误并保持任务与安装状态不变，不伪造回退。
- 本包不在默认发行版的 `[boot].enabled` 服务列表中，生产形态为 Observer 同源内嵌 HTTP 应用或 Kernel Provider 托管。
- 为保持对外契约不变，写动作（create/start/retry/adopt/rollback/cancel）的 Provider effect 目前仍沿用既有的 `EFFECT_OCCURRED` 约定，包括无状态变化的重复调用；如需改为严格按“真实发生变更”报告 effect，需要先显式确认契约差异并同步更新契约测试。
