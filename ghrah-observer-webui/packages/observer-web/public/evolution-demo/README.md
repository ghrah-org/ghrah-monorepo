# Evolution Workbench Demo

独立的 Evolution 静态演示页，保持既有工作台视觉，不占用主应用导航。

主应用里的正式 Vue 页面仍保留在 `src/pages/evolution.vue`，但“自进化”入口暂时隐藏；
本目录用于在没有完整后端时直接查看确认版页面。

## 入口

直接访问：

```text
/evolution-demo/index.html?api=<observer 管理面 HTTP base>
```

`api` 可省略；省略或 API 不可用时进入内置 Demo 数据。也可以用
`?api=http://127.0.0.1:8765` 连接独立的 evolution API。

## 本地开发

```bash
# 主应用 dev server
pnpm --filter @ghrah/observer-web dev

# 可选：独立 evolution API
$env:GHRAH_EVOLUTION_ROOT='C:\Users\10341\AppData\Local\Temp\ghrah-evolution-api'
$env:GHRAH_EVOLUTION_MODEL_ENDPOINT='glm-5.3'
uv run uvicorn ghrah.subject.evolution.app:create_app --factory --host 127.0.0.1 --port 8765
```

打开：

```text
http://127.0.0.1:5173/evolution-demo/index.html?api=http://127.0.0.1:8765
```

## 页面内容

- 任务列表、搜索、状态筛选
- 新建任务：轨迹多选、ability、模型 endpoint、`full` / `ingest`
- Pipeline 阶段、目标识别、参与分析、子任务、候选与评测、产物
- 运行 / 取消 / 刷新 / 采纳 / 回退
- Live API 不可用时自动使用内置 Demo 数据

第一切片只允许同一 project 内的轨迹；跨 project 选择会被后端拒绝。

## 接口

```text
GET  /api/v1/evolution/catalog/trajectories
GET  /api/v1/evolution/catalog/abilities
GET  /api/v1/evolution/models
GET  /api/v1/evolution/tasks
POST /api/v1/evolution/tasks
POST /api/v1/evolution/tasks/{id}/run
POST /api/v1/evolution/tasks/{id}/cancel
POST /api/v1/evolution/tasks/{id}/adopt
POST /api/v1/evolution/tasks/{id}/rollback
GET  /api/v1/evolution/tasks/{id}/events
GET  /api/v1/evolution/tasks/{id}/artifacts/{path}
```