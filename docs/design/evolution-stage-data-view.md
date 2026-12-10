# Evolution 任务详情：阶段数据视图

状态：设计稿 + 静态 Demo

Demo：`docs/design/evolution-stage-data-demo.html`

单任务数据接口：`docs/design/evolution-task-view-api.md`

## 1. 为什么改

Evolution 已经改为“全局 `evolution.db`，五阶段各一行 `task_state`”，任务不再生成 `task.json`、candidate 目录、轨迹包和成员快照。原任务详情的「产物」仍按文件列表展示，只剩 `task.json` 和 `evolution.db` 两个条目：

- 用户无法从文件列表看出任务执行到了哪一步、每一步产出了什么结论；
- 文件列表把“任务存储”和“任务结果”混在一起；
- candidate 已不持久化，继续保留“产物下载”会制造不存在的预期。

因此任务详情应从「文件浏览器」改为「阶段数据浏览器」：直接读 `task_state`，按阶段讲清“输入是什么、做了什么、产出了什么、为什么停止”。

## 2. 目标与非目标

目标：

- 用一个页面完整呈现 `task_context` + 五个阶段 + 报告；
- 每个阶段默认展示结论和证据，原始 JSON 按需展开；
- 明确表达“没有任务目录、没有 candidate 文件”这一新事实；
- 为后续 React 实现提供可直接照搬的信息架构和组件边界。

非目标：

- 本 Demo 不连接后端，不修改现有 API；
- 不在本 Demo 中实现真实后端的任务分页、筛选和搜索请求（Demo 内搜索/筛选只过滤本地示例数据）；
- 不替代 `docs/design/evolution-task-state-store.md` 的存储设计。

## 3. 信息架构

```text
┌ 左侧任务列表 ─┬ 顶部任务头（id / 状态 / decision / ability / pool / 存储 / eval set）
│               ├ 五阶段轨（采集 → 分析 → 合成 → 发布 → 评测）
│               ├ 内容标签（概览 / 采集 / 分析 / 合成 / 发布 / 评测 / 报告）
│               │   └ 当前阶段：KPI → 证据 → 原始状态
│               └ 右侧检查器（存储视图 / 阶段状态 / 数据操作）
└───────────────┴ 原始 JSON 抽屉（task_context / 各阶段 / report）
```

- 阶段轨是主叙事，不是装饰：每个节点显示阶段状态、revision、关键指标。
- 内容标签负责下钻；阶段轨和标签双向同步。
- 右侧检查器回答“数据存在哪、占多大、有没有任务目录”，不抢主内容。
- 原始状态抽屉统一查看 `task_context`、每个 `task_state.payload_json` 和实时报告。

## 4. 页面与数据绑定

### 4.1 概览

- Hero：`decision`、候选版本、结构校验结论、停止原因；
- KPI：轨迹数、记录数、聚类数、补丁数、候选版本、结构校验；
- 轨迹漏斗：`ingest.summary` 与 `participation.members`；
- 阶段数据量：五个 `task_state.bytes` 与 payload 总量；
- 成员汇总：`analysis.members` + `synthesis.members` + `aggregate.members` 合并。

### 4.2 采集归一化

- `goal_report` 的 total / included / excluded / needs_review；
- label 分布：`labels` 的 pass / fail / unknown 与 basis / confidence；
- 逐轨迹表：`goal_records` + `label_records`；
- `participation` 的成员级纳入/排除原因；
- `eval_split` 的 set id、正例数、是否可重放。

### 4.3 成员分析

- KPI：records、rejected、当前成员 pass/fail、轨迹覆盖；
- 成员 × 轨迹矩阵，用 pass/fail 着色；
- 成员切换 chips；
- 每条 record 展示 `success` / `failure_memory` / `failure_causes` / `novel_knowledge` 与 label；
- rejected record 单列，不混入成功经验。

### 4.4 聚类合成

- KPI：当前成员聚类数、提案数、已应用数、拒绝数；
- P8 聚类卡片：标题、机制、record ids；
- P10 已应用补丁表：file / op / rationale；
- P11 拒绝补丁：原始 JSON 或结构化原因；
- `changed_files` 快照：只存在于 `task_state.synthesis`，不写成员目录。

### 4.5 发布构建

- 版本流：base → candidate，`ready` / `no_patch`；
- package digest：完整值放 `title`，页面只显示短摘要；
- 成员变更表：added / changed / removed / patches；
- 发布链路：组合基线 → 替换成员 → 重生成 `ability.yaml` → 结构校验 → 安装；
- 明确文案：临时包在安装窗口后清理，没有 candidate 目录可下载。

### 4.6 评测决策

- 顶部 decision banner：adopt / manual_review / reject；
- 结构校验 checklist：逐项 ok / fail 与 detail；
- 评测集：set id、正例数、replayable、label digest；
- 模型对齐与 ablation：aligned、model、mismatch、budget stopped；
- cases 与 summary；无 case 时明确显示“没有可重放用例”。

### 4.7 报告

- 报告不是文件，而是 `build_report_from_states` 的实时返回值；
- 展示 summary、version、problems、changes、notices；
- 支持复制摘要和导出 JSON。

## 5. 状态覆盖

| 状态 | 页面表现 |
| --- | --- |
| `created/queued` | 阶段轨全部灰色，内容区显示“尚未开始”，无 KPI |
| `running` | 当前阶段高亮，已完成阶段可读，未完成阶段显示占位 |
| 阶段 `failed` | 该节点红色，展开错误码与 `error_detail`，后续阶段不可点 |
| `no_patch` | 发布阶段 amber，明确“没有可发布变更”，不展示版本流 |
| `manual_review` | 顶部 amber banner，展示未安装原因和结构校验结果 |
| `rejected` | 顶部 red banner，展示拒绝码与最后成功阶段 |
| `done` | 绿色完成态，展示 result_version 与安装信息 |

## 6. 建议 API

保留 `GET /tasks/{id}` 作为首屏摘要，新增阶段读取：

```text
GET /tasks/{id}/stages                 -> [{stage,status,revision,bytes,updated_at}]
GET /tasks/{id}/stages/{stage}         -> {stage,status,revision,payload}
GET /tasks/{id}/report                 -> build_report_from_states(...)
GET /tasks/{id}/events                 -> SSE 阶段状态变化（可选）
```

删除：

```text
GET /tasks/{id}/artifacts/{path}
```

前端只在打开原始抽屉或阶段详情时请求 payload；首屏不加载五个阶段全文。

## 7. React 落地建议

- `EvolutionTaskDetail`：任务头 + 阶段轨 + 内容标签 + 检查器；
- `StageRail`：`stages` 摘要数据，不读 payload；
- `StageOverview` / `IngestStage` / `AnalysisStage` / `SynthesisStage` / `AggregateStage` / `EvaluationStage` / `ReportView`；
- `RawStateDrawer`：按 stage 懒加载 payload；
- `StorageInspector`：四表行数 + payload 总量 + 任务目录恒 0；
- `DecisionBanner`、`KpiGrid`、`StageCard` 作为复用组件。

## 8. Demo 验证

- 单文件、无外部依赖，内嵌真实 mock 任务 `mock-20261209044332` 的状态数据（约 41.8 KB JSON）；
- 1443×891、1600×900、1024×768 三种宽度渲染通过；
- 交互：阶段轨、标签、成员切换、原始 JSON 抽屉、设计说明、报告导出、任务搜索/筛选；
- JavaScript 通过 `node --check`，内嵌 JSON 可解析。

## 9. 后续

1. 先按本信息架构实现 React 页面骨架和阶段摘要接口；
2. 补 `running/failed/no_patch/rejected` 的空态与错误态；
3. 再接入逐阶段 payload 懒加载和 SSE；
4. 最后删除前端「产物」入口和 `/artifacts` 调用。
