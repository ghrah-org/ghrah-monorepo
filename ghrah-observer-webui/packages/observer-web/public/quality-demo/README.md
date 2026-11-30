# Skill 质量检查

主界面左侧导航「质量检查」的入口 + 独立页面的可交互页面。

```text
public/quality-demo/index.html          # 单文件，无构建、无外部依赖
```

## 打开方式

从主界面左下导航「质量检查」点开（新标签页，自动带 `?api=<observer HTTP base>`）。也可以直接访问：

```text
http://127.0.0.1:5173/quality-demo/index.html                 # Demo 数据
http://127.0.0.1:5173/quality-demo/index.html?api=http://127.0.0.1:4112   # 连真实 API
http://127.0.0.1:5173/quality-demo/index.html#/quality        # 深链到质量检查页
```

## 两种数据来源

- **Demo 数据**：没有 `api` 参数时启用，全部交互本地模拟，用于评审交互与视觉。
- **Live API**：带 `api` 参数（或点顶部「连接 API」）时，走 Observer 管理面的 `/api/v1/quality`：
  - `GET  /config` → 任务根与配置
  - `GET  /tasks?limit=100` → 列表
  - `POST /tasks` → 创建（`auto_start=false` 落 `pending`）
  - `POST /tasks/{id}/start` → 启动
  - `GET  /tasks/{id}` → 状态（页面每 1.5 秒轮询在跑的任务）
  - `GET  /tasks/{id}/report` → 报告

后端装配在 `ghrah-subject/src/ghrah/subject/quality/`，挂在 Observer FastAPI 上，前缀 `/api/v1/quality`。
根目录与模型端点由环境变量提供：`GHRAH_QUALITY_ROOT`、`GHRAH_QUALITY_MODEL_ENDPOINT`、`GHRAH_QUALITY_AGENTCONF_DB`。

本地联调（FakeEngine，不耗模型）：

```bash
cd ghrah-monorepo
GHRAH_QUALITY_ROOT=$PWD/plans/ghrah-core/.dev-quality/checks \
  uv run uvicorn --app-dir plans/ghrah-core quality_dev_app:app --host 127.0.0.1 --port 8793
```

打开 `quality-demo/index.html?api=http://127.0.0.1:8793` 即可走真实建任务、启动、轮询、取报告。

## 页面结构

1. **主界面模拟**：复刻 Workbench 主界面（左侧项目导航 + Room 面板 + 空状态 + 右侧 Runtime）。
   左下导航新增「Skill 质量检查」入口，点击进入质量检查页；质量检查页左上「← 主界面」返回。
2. **质量检查页**：
   - 左栏：任务列表 + 过滤（全部 / 待启动 / 进行中 / 已完成 / 异常）；
   - 右栏：任务详情 —— **阶段步进器**、引擎统计、报告；
   - 顶部：Demo 数据标记、刷新、创建任务。

## 阶段步进器

执行卡按六个阶段显式展示进度（对齐 `CheckRunner._run` 与报告生成链路）：

| 阶段 | 副标题 | 完成时机 |
|---|---|---|
| 创建任务 | snapshot | `create` 落库 |
| 装配取证 | facts | `build_task` + `collect_facts` |
| 模型判定 | six items | agent 逐项给出结论（节点显示 `n/6`） |
| 归一化自检 | v1–v9 | `normalize_skill_items` + `validate_report` |
| 报告落库 | report | 写 `report_json` 并导出 YAML |
| 准入结论 | verdict | `decide_verdict` 产出 pass / pass_with_warn / reject |

节点状态：绿勾＝完成，蓝色脉冲＝进行中，琥珀＝等待启动，红叉＝失败（副标题显示错误码），紫色感叹号＝被中断。失败任务从失败阶段起保持灰色，能一眼看出停在哪一步。

## 交互（全部为本地模拟，不连后端）

| 操作 | 行为 |
|---|---|
| 创建任务 | 弹出表单，勾选「创建后立即启动」则创建即执行，不勾选则进入 `pending` |
| 启动 | 仅 `pending` / `interrupted` 可点；约 5 秒模拟 queued → running → done |
| 模拟崩溃 | 仅运行中可点；把任务打成 `interrupted`，再点「启动」可重跑并累计 attempts |
| 过滤 / 刷新 | 本地状态重渲染 |

## 状态与后端契约

Demo 的状态机与 `ghrah-core/src/ghrah/quality` 一致：

`pending → queued → running → done | failed`，另有 `interrupted`（被取消）与 `stale`（别的进程心跳过期，只读投影）。

对应能力（wire 视图见 `@ghrah/protocol` 的 `quality-control.generated.ts`）：

| Demo 操作 | 能力 | 入参 |
|---|---|---|
| 创建任务 | `abilities.quality_create` | `root` / `package` / `skill` / `auto_start` / 预算 |
| 启动 | `abilities.quality_start` | `root` / `check_id` |
| 列表与过滤 | `abilities.quality_list` | `root` / `limit` / `cursor` |
| 轮询状态 | `abilities.quality_status` | `root` / `check_id` |
| 报告 | `abilities.quality_result` | `root` / `check_id` |

接真实后端时把 `state.tasks` 换成 `quality_list` 的结果，`startTask` 换成 `quality_start`，
运行中的任务用 `quality_status` 轮询（建议 1–2 秒），`done` 后取 `quality_result`。