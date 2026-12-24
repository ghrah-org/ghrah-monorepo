# ghrah-evolution

观察已登记的 Agent 执行轨迹，为所选能力的成员提炼可审核的修改建议，并按任务流水线完成候选生成与评测。建议是否采纳由人决定；模块不自动修改运行中的能力。

## 当前运行形态

- `ghrah_evolution.app:create_app` 提供独立的 FastAPI 应用，接口前缀为 `/api/v1/evolution`，包括轨迹/能力目录、模型列表、任务创建与查询、view、start/retry/run/cancel、adopt/rollback 和 artifacts。入参与返回结构以路由和 OpenAPI 为准。
- 当前仓库版本中没有该服务的 Kernel provider 或 `ghrah.evolution/v1` 协议，也没有随默认发行版发布；不要把它登记为内核 provider。
- 独立启动示例：

  ```sh
  uv run uvicorn ghrah_evolution.app:create_app --factory --host 127.0.0.1 --port 8001
  ```

- 常用配置见 `EvolutionConfig.from_env`：`GHRAH_EVOLUTION_ROOT`、`GHRAH_EVOLUTION_MODE`、`GHRAH_EVOLUTION_API_TOKEN`、`GHRAH_EVOLUTION_SUBJECT_DB`、`GHRAH_EVOLUTION_GATEWAY_DB`、`GHRAH_EVOLUTION_MODEL_CHAT_COMPLETIONS_URL`、`GHRAH_EVOLUTION_MODEL_NAME`、`GHRAH_EVOLUTION_MODEL_API_KEY_ENV`。定向生成通过已有的 `ghrah-model-gateway` 完成。

## Web

`web/` 是原 Evolution 工作台的严格 TypeScript 迁移，构建入口为 `src/contribution.ts`，调用真实的 `/api/v1/evolution/*` 接口。它没有使用虚构的任务、证据或审批动作。需要宿主同源提供这些 REST 接口；当前 aiohttp Observer 没有挂载 FastAPI 或反向代理，因此本工作台尚未接入默认发行版实例。

```sh
pnpm --filter @ghrah/evolution-web test:unit
pnpm --filter @ghrah/evolution-web build
```

## 已知边界

- `rollback_task` 在当前 Core 没有卸载/版本回退接口时明确返回任务状态错误并保持任务与安装状态不变，不伪造回退。
- 本包要重新进入某安装实例的默认发行版，需要先实现真实的独立服务托管或 Observer 同源反代集成。
