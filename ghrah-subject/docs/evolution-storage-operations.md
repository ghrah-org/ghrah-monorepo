# Evolution 算法存储操作清单

本文描述 `ghrah.subject.evolution` 在**当前实现**下的全部本地存储操作。目标是把任务中间态收敛到
一个全局 SQLite 数据库，任务根下不再创建 `<task_id>/` 目录、轨迹包、候选包或成员快照。

## 1. 总原则

- 每个 Evolution 根目录只有一个 `evolution.db`；任务、上下文、子任务、阶段状态四张表都在其中。
- 阶段之间通过内存对象传参；数据库只负责持久化、查询和重启恢复，不参与正常路径的阶段间通信。
- 轨迹由来源 SQLite 按 `pool.refs` 重建，不写轨迹包。
- 候选包只在最终安装时临时生成，安装或评测结束后删除，不长期保存。
- 任务根下不再有 `task.json`、`api_request.json`、`report.json`、`run_*.json`。
- 基础 ability 包和来源 SQLite 是只读输入；除安装目录外，算法不修改它们。

## 2. 路径总览

| 路径 | 读/写 | 说明 |
| --- | --- | --- |
| `<root>/evolution.db` | 读/写 | 任务状态库，WAL 模式 |
| `<root>/label_events/` | 读 | 外部 label 事件账本（只读快照来源） |
| `<ability.package_root>/` | 读 | 基线 ability 包，`SKILL.md`、`references/*.md` 与静态资产 |
| `<source.path>` / `<sources[].path>` | 读 | 来源会话 SQLite，按需打开读取轨迹 |
| `<install_root>/<namespace>/<name>/<version>/` | 写 | `AbilityInstaller` 安装的新版本目录 |
| 系统临时目录 `/.evolution-build-*/package/` | 写 | 最终安装用的临时完整 ability 包，`finally` 中删除 |

## 3. 数据库结构

### `tasks`

任务管理事实：`task_id`（主键）、`status`、`created_at`、`started_at`、`finished_at`、
`running_since`、`result_version`、`error_code`、`error_detail`、`revision`。

任务状态：`created/queued/ingesting/analyzing/running/aggregating/evaluating/done/rejected/failed`。
阶段级事实在 `task_state` 中记录，任务行只保留上层状态。

### `task_context`

公共输入，每个任务一行：`task_id`（主键）、`schema_version`、`context_json`、
`context_sha256`、`revision`、`created_at`、`updated_at`。

`context_json` 包含：

- `task_id`、`created_at`
- `ability`：`full_name/version/digest/package_root`
- `check_report`：质量检查报告
- `pool`：轨迹引用、数量与摘要
- `source`、`sources`：来源库快照（路径与 SHA256）
- `selections`：project/session/branch 选择
- `label_snapshot`：`as_of/sha256/count`
- `members`：基线的 `key/type/member_sha256`
- Web 服务额外写入 `request`：`source_db/sources/ability_root/model_endpoint/session_ids/selections/mode`

上下文只在任务 `created` 状态可修改；任务开始后只读。

### `subtasks`

成员分析子任务：`task_id + member_key` 复合主键，另有 `member_type`、`member_sha256`、
`status`、`attempts`、`last_error`、`updated_at`。状态为
`pending/running/succeeded/failed/skipped`。

### `task_state`

阶段中间态：`task_id + stage` 复合主键，`stage` 取
`ingest/analysis/synthesis/aggregate/evaluation` 之一；另有 `status`（`running/succeeded/failed/skipped`）、
`revision`、`schema_version`、`payload_json`、`payload_sha256`、`created_at`、`updated_at`。

索引：

- `idx_subtasks_task(task_id)`
- `idx_subtasks_member(member_key)`
- `idx_task_state_task(task_id)`
- `idx_task_state_stage_status(stage, status)`

四张表均以 `task_id` 外键级联删除；删除任务会同时删除上下文、子任务与阶段状态。

## 4. 创建任务

`create_task(...)`：

1. 读来源 SQLite / 基线 ability / 检查报告 / 外部 label 账本；
2. 组装 `context`；
3. `TaskStore(root/"evolution.db").create_task(TaskRecord(...), context)`，同一事务写 `tasks` 与 `task_context`；
4. 不创建任务目录，不写 `task.json`，不写 `ingest/label_snapshot.json`。

Web 服务的 `create` / `create_from_catalog` 在创建后把运行请求写入 `task_context["request"]`。

## 5. 五个阶段

### 5.1 `ingest`

`run_task(...)` 从 `task_context` 读取 `pool/source/sources/label_snapshot`，按需从来源 SQLite
重建轨迹，在内存中完成：

- P0 目标判定；
- label 判定（规则 + unknown 模型兜底）；
- participation 计算；
- eval split 划分；
- 创建 `subtasks` 行。

返回内存对象，由 pipeline 写一行 `task_state(stage='ingest')`。payload 只含
`status/goal_report/labels/label_records/participation/eval_split/summary`，不含轨迹正文。

### 5.2 `analysis`

`run_analysis_stage(...)` 遍历参与成员：

- 从 `task_context["ability"]["package_root"]/skills/<member_key>/SKILL.md` 读取成员正文；
- 从来源 SQLite 重建该成员参与轨迹；
- 调 P0/P2/P3 生成诊断记录与经验；
- 更新 `subtasks` 为该成员 `succeeded/failed`。

结果写一行 `task_state(stage='analysis')`，包含每个成员的 `records/rejected` 与汇总。

### 5.3 `synthesis`

`run_synthesis_stage(...)` 对每个成功成员：

- P8 聚类；
- P10 生成补丁提案；
- P11 reducer 合并提案；
- 在内存中应用补丁，得到 `changed_files/removed_files`。

结果写一行 `task_state(stage='synthesis')`，只含聚类、提案、实际应用/拒绝的补丁与变更文件，
不写成员文件快照。

### 5.4 `aggregate`

`build_release_stage(...)`：

- 汇总各成员的 `changed_files/removed_files`；
- 在 `tempfile.mkdtemp(prefix=".evolution-build-")/package` 复制基线并替换目标成员文件；
- 重新生成 `ability.yaml`，计算包摘要；
- 结果写一行 `task_state(stage='aggregate')`，含新版本、摘要、成员变更与 warnings；
- 返回临时包路径；不生成长期 `candidate/` 目录。

无任何文件变更时返回 `status=no_patch`，任务置 `rejected`。

### 5.5 `evaluation`

`evaluate_package(...)`：

- 校验临时候选包；
- 按 eval split 从来源 SQLite 重建轨迹并做可选 replay；
- 计算 `cases/ablation/summary/decision`；
- 结果写一行 `task_state(stage='evaluation')`。

`decision == "adopt"` 时 `install_package(...)` 调 `AbilityInstaller.install(temp_package)`，
安装到 `<install_root>/<namespace>/<name>/<version>/`，并把安装结果写回 evaluation payload。
其他 decision 不安装；临时包在 `finally` 中删除。

## 6. 报告与 Web 服务

- 报告不落盘；`build_report_from_states(...)` 从 `tasks` + `task_context` + `task_state` 生成返回给 API/UI。
- `EvolutionService.get()` 用 `TaskStore.get_task_bundle()` 读取任务、上下文、子任务和阶段状态。
- `list_tasks/start/retry/claim/claim_next/recover_orphans` 都只操作全局 `evolution.db`。
- 任务目录下载接口 `/tasks/{id}/artifacts/{path}` 已移除，固定返回 404。
- `retry()`：`reset_failed_task()` 把任务改回 `created`，并 `delete_states(task_id)` 清空阶段状态；上下文保留。

## 7. 并发与恢复

- `TaskStore` 每个实例一个 SQLite 连接，启用 `foreign_keys=ON`、`busy_timeout=5000`、`journal_mode=WAL`。
- 任务领取使用条件 `UPDATE`，只有 `created → queued`、`queued → ingesting` 等满足前置状态才成功。
- 阶段写入使用 `revision` CAS；重启后通过 `task_state` 判断从哪个阶段继续。
- `recover_orphans()` 把 `ingesting/analyzing/running/aggregating/evaluating` 等中间状态改回 `queued`。
- 安装目录由 `AbilityInstaller` 负责：临时目录复制、逐文件摘要校验、写版本锁、`os.replace` 原子切换；
  卸载先 rename 到 `.trash` 再删除。

## 8. 明确不落盘的内容

- 轨迹包（`trajectories/<id>/`）
- 任务目录（`<root>/<task_id>/`）
- `task.json`、`api_request.json`、`report.json`、`run_result.json`、`run_error.json`、`run_cancelled.json`
- `ingest/*.json/jsonl`、`ingest/labels/records.json`、`participation.json`、`eval_split.json`
- `members/<key>/records.json`、`result.json`、`patch/`
- 长期 `candidate/`、`delta.yaml`、`evaluation.yaml`、`adoption.json`

这些内容要么在 `task_context` / `task_state` 中，要么由来源 SQLite 重建，要么只在安装时临时物化。