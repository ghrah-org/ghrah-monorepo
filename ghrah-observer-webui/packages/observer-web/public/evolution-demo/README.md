# Evolution Workbench

由 `observer-web` 主页面左侧导航「自进化」打开，单独新标签页，不共享主页面组件和路由。

## 入口

主页面左侧 Project 视图区域新增「自进化」入口；点击后打开：

```text
/evolution-demo/index.html?api=<observer 管理面 HTTP base>
```

`api` 由主页面连接状态自动带上；没有 `api` 时进入内置 Demo 数据。

## 本地开发

```bash
# evolution API（单独进程）
$env:GHRAH_EVOLUTION_ROOT='C:\Users\10341\AppData\Local\Temp\ghrah-evolution-api'
$env:GHRAH_EVOLUTION_MODEL_ENDPOINT='glm-5.3'
uv run uvicorn ghrah.subject.evolution.app:create_app --factory --host 127.0.0.1 --port 8765

# 主页面
pnpm --filter @ghrah/observer-web dev
```

打开主页面后从左侧「自进化」进入；页面会把当前 observer 的 HTTP base 带过去。

## 新建任务

1. 打开「+ 新建任务」；
2. 左侧加载当前发行版跨 project 的 session 轨迹（按 `session_id` 切割）；
3. 右侧加载当前安装的 ability（同名取最新版本）和 agentconf 模型 endpoint；
4. 多选轨迹 + 单选 ability，选择 model endpoint 与运行模式；
5. 创建后只写入任务库（`created`），后台 worker 自动扫描并执行；
6. 运行中通过 SSE 接收状态；点「取消」会请求协作取消，当前阶段收尾后停止；
7. 「候选与评测」页签查看候选版本、T1 校验、decision，以及采纳/回退按钮。

Worker 默认随 Subject/Observer 进程内启动；需要独立进程时设置
`GHRAH_EVOLUTION_WORKER_MODE=external`，单独运行：

```text
uv run python -m ghrah.subject.evolution.worker
```

运行模式：

- `full`：成员分析 → 补丁 → 候选 → 评测；
- `ingest`：只到采集 + 目标识别 + 参与分析。

第一切片只允许同一 project 内的轨迹；跨 project 选择会被后端拒绝。

## 新增接口

```text
GET  /api/v1/evolution/catalog/trajectories
GET  /api/v1/evolution/catalog/abilities
GET  /api/v1/evolution/models
POST /api/v1/evolution/tasks/{id}/adopt
POST /api/v1/evolution/tasks/{id}/rollback
GET  /api/v1/evolution/tasks/{id}/artifacts/{path}
```

本地主页面入口传入的 `api` 是安装态 4112 时，页面会尝试回退到
`http://127.0.0.1:8765`（仅 loopback 开发环境），便于工作树 API 联调。

## 当前边界

- 只到采集 + 目标识别 + 参与分析；候选版本/评测/采纳页面预留。
- Live API 只返回 goal 汇总，逐条 goal 记录是 Demo 数据；V1 补接口。
- 没有认证，仅适合本地联调；上线前需要 project scope + 路径 allowlist。
- `check_report` 是 subject 适配层的占位报告，不是真实检查器。