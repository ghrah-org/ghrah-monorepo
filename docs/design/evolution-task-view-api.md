# Evolution 任务视图 API（单任务单请求）

本文回答两个问题：

1. `evolution-stage-data-demo.html` 中展示的数据，哪些是算法真实落盘的，哪些是页面派生或演示占位？
2. 如果页面只查一个任务，如何用一个接口返回整页所需数据，同时避免当前 `list_tasks()` 的 N+1 和多次阶段查询？

结论先行：

- **五个阶段的业务 payload 都是真实落盘的**，位于 `evolution.db` 的 `task_state.payload_json`；任务输入在 `task_context.context_json`，子任务在 `subtasks`。
- **页面上的耗时、字节数、行数、成员类型、报告不是独立落盘字段**，应由服务端从状态派生；其中耗时依赖 `tasks.finished_at`，该字段已由算法终态写入。
- **Demo 中有 4 处演示占位**：`1m 12s` 耗时、`29.3 KB` 总量、成员类型固定 `skill`、`task_state 5 行`；另外两条 ghost 任务与部分说明文案是静态的。这些不能当作“已落盘数据”。
- 单任务接口建议新增 `GET /api/v1/evolution/tasks/{task_id}/view`，一次返回 `task + context + subtasks + 五个 stage + report + storage`，用 4 条 SQLite 查询完成，不读写任务目录，支持 `ETag`/`304` 和 gzip。

---

## 1. 落盘审计

审计对象：`D:\codeWorkSpace\evolution-standalone\work\mock-runs\evolution.db` 中的 `mock-20261209044332`。

### 1.1 与 Demo 逐项对比

| 页面数据 | 真实来源 | 审计结果 |
| --- | --- | --- |
| 任务 ID、状态、创建/开始时间、结果版本 | `tasks` | 与 Demo 完全一致 |
| ability 名称/基线版本/摘要、pool、输入、成员清单、check report | `task_context.context_json` | 与 Demo 一致；Demo 只把 `ability.package_root` 做了展示脱敏 |
| 阶段状态、revision、payload | `task_state` | 五个阶段的 `payload`、`status`、`revision` 与 Demo 完全一致 |
| 子任务成员、类型、状态、尝试次数 | `subtasks` | 与 Demo 完全一致 |
| 阶段时间 | `task_state.updated_at` | Demo 未内嵌该字段 |
| 耗时 | `tasks.started_at/finished_at` | **Demo 的 `1m 12s` 是伪造的**：该任务 `finished_at=null`，最后阶段 `evaluation.updated_at` 为 `04:43:33.215620`，实际耗时约 **412 ms** |
| 阶段字节数 | `length(CAST(payload_json AS BLOB))` | Demo 的 `bytes` 与库中 UTF-8 字节一致（ingest 9,136、evaluation 2,331）；`length(payload_json)` 返回的字符数 8,806/2,325 不是字节数 |
| 顶部“状态数据 29.3 KB” | 无字段，页面自算 | Demo 用 `sum(stage.bytes) + subtasks*64` 估算，既加了一个 64 B/子任务的魔数，也漏掉 context；真实 context + stages 总量为 **33,461 B**（context 3,704 + stages 29,757） |
| 存储卡 `task_state 5 行` | `count(task_state)` | Demo 硬编码 5；失败任务可能只有 1~4 行 |
| 成员类型 `skill` | `context.members[].type` / `subtasks.member_type` | Demo 硬编码 `skill`；该任务实际有 5 个 `operation`、4 个 `skill`，只是参与分析的 4 个成员恰好都是 `skill` |
| 报告 `report` | 由五阶段状态实时生成 | 不在库中；除 `generated_at` 外与 `build_report_from_states()` 输出完全一致 |
| 任务列表另外两条任务 | 无 | Demo 占位 ghost 任务 |
| Hero 文案、部分 KPI hint | 可由 `decision/summary` 派生 | Demo 静态写死 |

### 1.2 两个已修复的数据缺陷

**（1）成功路径没有写 `finished_at`**

`ghrah-subject/src/ghrah/subject/evolution/core/tasks/pipeline.py` 原先的所有终态都只更新了 `status`：

- ingest 模式：`store.update_task(task_id, status="done")`
- 无补丁：`store.update_task(task_id, status="rejected", error_code="no_patch")`
- 采纳：`store.update_task(task_id, status="done", result_version=...)`
- 拒绝/人工复核：`store.update_task(task_id, status=final_status)`

`tasks.finished_at` 因此为 `NULL`，`EvolutionService.get()` 无法算出真实耗时，Demo 才用了 `start + 72000ms` 的兜底。现在上述所有终态都统一写入 `finished_at=finish_at`；`run_task()` 内部的 rejected 分支同样会写。

**（2）`evaluation.candidate` 记的是基线版本**

`release/evaluation.py` 原第 141 行使用 `context["ability"]["version"]` 作为 candidate，实际得到 `0.6.6`；而 aggregate 产生的新版本是 `0.6.7`。单接口会把 evaluation payload 原样返回，因此现在由 pipeline 传入候选版本：

- `evaluate_package(..., candidate_version=aggregate["ability"]["new_version"])`；
- 读取约定仍是：**候选版本以 `aggregate.ability.new_version` 为准，`evaluation.candidate` 仅作兼容字段**。

### 1.3 不需要落盘、但可以稳定派生的字段

以下字段不进入 SQLite，也不应该为了页面新增列：

- `duration_ms`：由 `started_at/finished_at` 计算；缺失时为 `null`，页面显示“未记录”，不得伪造。
- `payload_bytes`、`storage.bytes`：由 SQL `length(CAST(... AS BLOB))` 计算。
- `storage.rows`：由四张表的真实行数计算。
- `members[]` 的合并视图：由 `context.members + subtasks + analysis + synthesis` 关联得到。
- `report`：由五个 stage 状态实时生成；`generated_at` 应使用稳定的观察时间（见 3.7）。
- `capabilities`：由任务状态、decision、result_version 派生。

---

## 2. 端点

### 2.1 路由

```http
GET /api/v1/evolution/tasks/{task_id}/view
```

命名说明：`/view` 是面向页面的只读投影，不是新的领域资源；保留现有 `GET /tasks/{task_id}` 作为兼容接口，内部可以复用同一个 service 方法。

### 2.2 请求

| 项目 | 说明 |
| --- | --- |
| Path | `task_id`，任务 ID |
| Header | `x-evolution-token`，与现有 evolution API 一致 |
| Header | `If-None-Match`，可选；值为上次响应的 `ETag` |
| Query | 无；该接口默认返回整页所需全部数据 |
| Body | 无 |

### 2.3 缓存与压缩

| Header | 值 |
| --- | --- |
| `Content-Type` | `application/json; charset=utf-8` |
| `Content-Encoding` | `gzip`（由服务端中间件按 `Accept-Encoding` 协商） |
| `ETag` | 强校验器，例如 `"sha256:8f3d..."`，计算方式见 3.10 |
| `Cache-Control` | `private, no-cache` |
| `Vary` | `Accept-Encoding` |

`no-cache` 不是不缓存，而是每次使用前必须用 `ETag` 回源校验；命中时返回 `304`，不传响应体。

### 2.4 状态码

| 状态码 | 场景 |
| --- | --- |
| `200` | 成功，返回完整视图 |
| `304` | `If-None-Match` 与当前 `ETag` 一致 |
| `401` | token 缺失或错误 |
| `404` | 任务或 context 不存在 |
| `500` | 数据库/报告生成异常 |

---

## 3. 响应

### 3.1 顶层结构

```json
{
  "schema_version": "evolution.task-view/1",
  "task": {},
  "context": {},
  "context_meta": {},
  "members": [],
  "subtasks": [],
  "stages": {},
  "stage_order": ["ingest", "analysis", "synthesis", "aggregate", "evaluation"],
  "report": {},
  "storage": {},
  "capabilities": {},
  "etag": "\"sha256:...\""
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schema_version` | string | 响应契约版本；与 `task_state.schema_version` 不同 |
| `task` | object | 任务管理字段 + 派生耗时 |
| `context` | object | `task_context.context_json` 原样内容 |
| `context_meta` | object | context 的 revision/hash/时间，供调试与 ETag |
| `members` | array | 页面用的成员合并视图；原始数据仍在 context/analysis/synthesis |
| `subtasks` | array | `subtasks` 表原始行 |
| `stages` | object | 五个阶段的完整状态，按阶段名索引 |
| `stage_order` | array | 固定顺序；JSON 对象键顺序不可依赖 |
| `report` | object | 由阶段状态生成的报告 |
| `storage` | object | 行数与精确 JSON 字节数 |
| `capabilities` | object | 页面按钮可用性 |
| `etag` | string | 与响应头 `ETag` 相同，便于前端缓存 |

### 3.2 `task`

```json
{
  "task_id": "mock-20261209044332",
  "status": "done",
  "created_at": "2026-12-09T04:43:32.799521+00:00",
  "started_at": "2026-12-09T04:43:32.803738+00:00",
  "finished_at": "2026-12-09T04:43:33.215620+00:00",
  "duration_ms": 412,
  "running_since": null,
  "result_version": null,
  "error_code": null,
  "error_detail": null,
  "revision": 6
}
```

- `duration_ms = finished_at - started_at`，任一为空则为 `null`。
- `finished_at` 必须是算法终态写入的真实时间；缺失时前端显示“未记录”，**不得兜底 72 秒**。
- `result_version` 只在自动安装成功后写入；`manual_review` 为 `null` 是正确语义。

### 3.3 `context`

返回 `task_context.context_json`，不裁剪业务字段。当前形状：

```json
{
  "task_id": "...",
  "created_at": "...",
  "ability": {
    "full_name": "ghrah-workbench.cutter-agent",
    "version": "0.6.6",
    "digest": "sha256:...",
    "package_root": "..."
  },
  "input": {"kind": "session_trajectory", "count": 6, "sha256": "..."},
  "pool": {"count": 6, "sha256": "...", "refs": []},
  "members": [{"key": "...", "type": "skill", "member_sha256": "..."}],
  "check_report": {},
  "label_snapshot": {},
  "source": {},
  "sources": [],
  "selections": [],
  "request": {}
}
```

`context_meta`：

```json
{
  "schema_version": 2,
  "revision": 1,
  "sha256": "sha256:...",
  "created_at": "...",
  "updated_at": "..."
}
```

安全说明：`ability.package_root` 是本机路径，仅供受信内部 UI 使用；如果该 API 会跨信任边界暴露，应在序列化层统一脱敏，而不是改 `context_sha256`。

### 3.4 `members`

服务端把成员的多张视图合并，避免前端二次 join：

```json
[
  {
    "key": "cutting-tool-cam",
    "type": "skill",
    "member_sha256": "sha256:...",
    "subtask": {
      "status": "succeeded",
      "attempts": 1,
      "last_error": null,
      "updated_at": "..."
    },
    "analysis": {"status": "succeeded", "records": 6, "rejected": 0},
    "synthesis": {"status": "succeeded", "patches": 2, "changed_files": 2}
  }
]
```

- `type` 来自 `context.members[].type` 或 `subtasks.member_type`，**不再由前端写死**。
- `analysis`/`synthesis` 对未参与该阶段的成员为 `null`。
- 原始 `analysis.payload.members` 和 `synthesis.payload.members` 仍完整保留在 `stages` 中。

### 3.5 `subtasks`

```json
[
  {
    "member_key": "cutting-tool-cam",
    "member_type": "skill",
    "member_sha256": "sha256:...",
    "status": "succeeded",
    "attempts": 1,
    "last_error": null,
    "updated_at": "..."
  }
]
```

### 3.6 `stages`

对象键为阶段名，每个值：

```json
{
  "stage": "ingest",
  "status": "succeeded",
  "revision": 1,
  "schema_version": 2,
  "payload_sha256": "sha256:...",
  "created_at": "...",
  "updated_at": "...",
  "payload_bytes": 9136,
  "payload": {}
}
```

- `payload` 是 `task_state.payload_json` 的解析结果，服务端不做字段改写。
- `payload_bytes` 是 `length(CAST(payload_json AS BLOB))`，即 UTF-8 JSON 字节数，不是 SQLite 文件页大小。
- `status`：`running | succeeded | failed | skipped`；正常五阶段为 `succeeded`。
- 失败任务允许只返回已有阶段；`stage_order` 始终给全量顺序，前端按实际存在的键渲染。

### 3.7 `report`

沿用 `build_report_from_states()` 的结构：

```json
{
  "task_id": "...",
  "generated_at": "2026-12-09T04:43:33.215620+00:00",
  "mode": "full",
  "status": "done",
  "decision": "manual_review",
  "ability": {},
  "summary": {},
  "problems": [],
  "changes": [],
  "verification": {},
  "version": {},
  "notices": [],
  "error": null
}
```

**`generated_at` 必须稳定**：使用 `task.finished_at`，缺失时用 `max(stage.updated_at)`，再缺失用 `task.created_at`。不能让 `build_report_from_states()` 内部每次 `datetime.now()` 破坏 `ETag` 的“同一实体同一表示”语义。

### 3.8 `storage`

```json
{
  "measure": "UTF-8 JSON bytes; excludes SQLite page overhead",
  "rows": {
    "tasks": 1,
    "task_context": 1,
    "subtasks": 4,
    "task_state": 5
  },
  "bytes": {
    "context": 3704,
    "stages": {
      "ingest": 9136,
      "analysis": 10876,
      "synthesis": 5414,
      "aggregate": 2000,
      "evaluation": 2331
    },
    "stage_total": 29757,
    "context_plus_stages": 33461
  }
}
```

页面上的“状态数据”显示 `context_plus_stages`，不再使用 `stage 字节 + 子任务数 × 64` 的估算。

### 3.9 `capabilities`

```json
{
  "start": false,
  "retry": false,
  "cancel": false,
  "adopt": false,
  "rollback": false,
  "refresh": true,
  "download_artifacts": false
}
```

| 字段 | 为 true 的条件 |
| --- | --- |
| `start` | `task.status in {"created","queued"}` 且当前没有执行中的 job |
| `retry` | `task.status == "failed"` |
| `cancel` | `task.status in {"ingesting","analyzing","running","aggregating","evaluating"}` |
| `adopt` | `decision == "adopt"` 且尚未记录 `adoption`（当前流水线自动安装时通常为 false） |
| `rollback` | `task.result_version` 非空 |
| `refresh` | 恒为 true；只刷新当前任务视图，不触发任务执行 |
| `download_artifacts` | 恒为 false；候选包只在 aggregate/evaluation 期间临时存在 |

### 3.10 `ETag`

强 ETag，按以下字段做 SHA-256：

```text
schema_version
task.revision
context.schema_version
context.revision
context.context_sha256
for each state in stage_order:
  stage
  state.revision
  state.status
  state.payload_sha256
```

输出形如 `"sha256:8f3d..."`。不包含 `report.generated_at`（它已经稳定），也不包含请求时间、服务进程信息、响应体中的 `etag` 自身。

---

## 4. 页面字段映射

| 页面元素 | 视图字段 | 说明 |
| --- | --- | --- |
| 任务标题/状态/ability | `task.task_id/status`、`context.ability` | 真实落盘 |
| 创建时间、耗时 | `task.created_at`、`task.duration_ms` | 耗时派生；`null` 显示“未记录” |
| `pool N 条轨迹` | `context.pool.count` | 真实落盘 |
| `eval-...` | `stages.ingest.payload.eval_split.set_id` | 真实落盘 |
| `状态数据 N KB` | `storage.bytes.context_plus_stages` | 精确派生 |
| 阶段轨状态/rev/字节 | `stages[stage].status/revision/payload_bytes` | 状态与字节均来自库 |
| 标签页计数 | `stages.ingest.payload.summary`、`analysis.payload.summary`、`synthesis.payload.summary`、`aggregate.payload.members.length`、`evaluation.payload.verification.checks.length` | 真实 payload |
| 采集表 | `stages.ingest.payload.goal_report.records`、`labels`、`participation`、`eval_split` | 真实落盘 |
| 分析成员卡 | `stages.analysis.payload.members[]` | 真实落盘；类型用 `members[].type` |
| 合成聚类/补丁 | `stages.synthesis.payload.members[]` | 真实落盘，含 `changed_files` 正文 |
| 发布版本/摘要/成员 | `stages.aggregate.payload.ability`、`members`、`warnings` | 真实落盘 |
| 评测校验/用例/决策 | `stages.evaluation.payload.*` | 真实落盘 |
| 报告 | `report` | 实时派生，不落盘 |
| 存储检查器 | `storage.rows/bytes` | 精确派生 |
| 按钮 | `capabilities` | 派生 |
| 左侧任务列表 | 列表接口摘要 | 不应调用本接口 N 次 |

---

## 5. 阶段 payload 契约

`stages.*.payload` 原样返回，以下是当前字段清单，供前端 TypeScript 类型定义使用。

### 5.1 ingest

```text
schema_version, status, goal_report, labels, label_records, participation, eval_split, summary
```

- `goal_report`: `status/error_code/excluded_ratio/threshold/total/included_count/excluded_count/needs_review_count/records`
- `goal_report.records[]`: `traj_id/filter_status/decision{relevant,task_type,confidence,main_goal,rationale}`
- `labels`: `{traj_id: {status,basis,confidence,failure_mode,state,conflict,evidence}}`
- `summary`: `trajectories/included/excluded/needs_review/participating/evolvable`

### 5.2 analysis

```text
schema_version, members, summary
```

- `members[]`: `member_key/status/error/records/rejected`
- `records[]`: `record_id/traj_id/member_key/role/label/failure_causes/failure_memory/lean_path/success_memory/novel_knowledge/out_of_scope/scope_note`
- `summary`: `records/rejected`

### 5.3 synthesis

```text
schema_version, members, summary
```

- `members[]`: `member_key/status/error/clusters/proposed/applied/rejected/patch_changes/changed_files/removed_files`
- `clusters[]`: `cluster_id/member_key/title/mechanism/count/record_ids/basis/representative/evidence_turns`
- `applied[]`: `file/op/rationale`
- `changed_files`: `{path: content}`，正文可能较大
- `summary`: `members/patches`

### 5.4 aggregate

```text
schema_version, status, ability, members, warnings
```

- `ability`: `full_name/base_version/new_version/package_digest`
- `members[]`: `member_key/files_changed/files_added/files_removed/patch_changes/member_digest`
- `status`: `ready | no_patch`

### 5.5 evaluation

```text
schema_version, task_id, baseline, candidate, decision, eval_set,
model_alignment, verification, cases, ablation, summary[, adoption]
```

- `candidate` 必须是候选新版本；以 `aggregate.ability.new_version` 为准。
- `verification`: `ok/checks/violations/digest`
- `eval_set`: `set_id/sha256/group_by/label_snapshot_sha256/positives/negatives_by_cluster/label_basis_mix/not_replayable`
- `model_alignment`: `aligned/baseline_model/used_model/mismatch_cases`
- `cases[]`: `traj_id/kind/label_basis/baseline_ok/candidate_ok/steps/produced_output/violation_before/violation_after/step_delta/compare_verdict/flaky`
- `ablation`: `cached/step_ratio_s1_median/step_ratio_s0_median/ablation_output_delta/cases`
- `summary`: `regression_count/flaky_count/fixed_clusters/unfixed_clusters/step_delta_median/budget_stopped/t1_ok/t1_violations`
- `adoption`: 仅 `decision=adopt` 且安装完成后存在：`full_name/version/root/package_digest/already_installed/task_id`

---

## 6. 性能设计

### 6.1 单次查询路径

`get_view(task_id)` 只做：

1. `tasks` 一行；
2. `task_context` 一行；
3. `subtasks` 按 `member_key` 排序；
4. `task_state` 按 `_STAGE_ORDER` 排序；
5. 在响应序列化时生成 `report` 和 `members` 合并视图。

不扫描任务目录、不读 `task.json`、不读 `candidate/`、不重新计算 digest、不写报告文件。SQLite 本地读，4 条查询即可；读事务使用同一个连接/快照，保证五阶段来自同一时点。

### 6.2 字节数与行数

不要在 Python 里重新序列化 payload 再量长度。SQL 直接返回：

```sql
select stage, status, revision, schema_version, payload_json,
       length(cast(payload_json as blob)) as payload_bytes,
       payload_sha256, created_at, updated_at
from task_state
where task_id = ?
```

context 同理：

```sql
select context_json, length(cast(context_json as blob)) as context_bytes,
       context_sha256, revision, schema_version, created_at, updated_at
from task_context
where task_id = ?
```

### 6.3 列表接口不能调用本接口 N 次

当前 `EvolutionService.list_tasks()` 对每个任务调用 `get()`，会重复拉取所有阶段 payload。列表页只需要摘要，建议改为一条聚合查询：

```sql
select t.task_id, t.status, t.created_at, t.started_at, t.finished_at,
       t.result_version, t.error_code,
       json_extract(c.context_json, '$.ability.full_name') as ability_full_name,
       json_extract(c.context_json, '$.ability.version') as ability_version,
       (select count(*) from subtasks s where s.task_id = t.task_id) as subtask_count,
       (select count(*) from task_state st where st.task_id = t.task_id) as stage_count,
       (select json_extract(st.payload_json, '$.decision')
          from task_state st
         where st.task_id = t.task_id and st.stage = 'evaluation') as decision
from tasks t
left join task_context c on c.task_id = t.task_id
where (? is null or (t.created_at, t.task_id) < (?, ?))
order by t.created_at desc, t.task_id desc
limit ?
```

`GET /tasks` 返回摘要；本接口只用于打开单个任务详情。这样列表不会因为 N 个任务 × 5 个阶段 payload 而爆量。

列表响应：

```json
{
  "items": [
    {
      "task_id": "mock-20261209044332",
      "status": "done",
      "created_at": "2026-12-09T04:43:32.799521+00:00",
      "started_at": "2026-12-09T04:43:32.803738+00:00",
      "finished_at": "2026-12-09T04:43:33.215620+00:00",
      "duration_ms": 412,
      "result_version": null,
      "error_code": null,
      "ability": {
        "full_name": "ghrah-workbench.cutter-agent",
        "version": "0.6.6"
      },
      "decision": "manual_review",
      "subtask_count": 4,
      "stage_count": 5,
      "payload_bytes": 33461
    }
  ],
  "next_cursor": null
}
```

- `limit` 默认 50，最大 200；`cursor` 使用 `created_at + task_id` 编码，避免 offset 深翻页。
- 列表的 `payload_bytes` 是 context + 五阶段 payload 的合计，仍然只做 `length()`，不反序列化 payload。
- 如果需要按状态筛选，增加 `?status=failed`；不要在前端对全量列表做筛选。

### 6.4 响应体积与压缩

以 mock 任务为例：context 3.6 KB + 五阶段 payload 29.1 KB，总计约 32.7 KiB；gzip 后通常小于 10 KB。真实任务中 `synthesis.changed_files` 和 `evaluation.cases` 可能显著增大：

- 默认仍返回全量，满足“一个任务一个接口”；
- 服务端启用 gzip；
- 不把报告再单独落盘，避免重复存储；
- 如未来出现 MB 级任务，再增加 `?omit=changed_files,cases` 的显式裁剪，而不是默认拆成多个接口。

### 6.5 缓存语义

- `ETag` 基于状态修订号与 payload hash，任务状态更新、阶段重跑、重试清空 state 都会改变 ETag。
- `304` 时浏览器继续用本地 JSON，页面无需再次渲染大对象。
- 不使用 `max-age` 长缓存：算法状态会在后台变化，必须回源校验。

---

## 7. 兼容与迁移

1. 新增 `/tasks/{task_id}/view`，不动现有 `/tasks/{task_id}` 的返回字段，前端先切新接口。
2. `GET /tasks` 改为摘要返回；若需要兼容旧客户端，保留 `?view=full`，但内部仍应避免 N+1。
3. `EvolutionService.get()` 可保留作为兼容层，内部复用 `get_view()` 后裁剪；不建议复制两套查询。
4. `artifact` 路由继续 404；视图不返回 `candidate_files/artifacts`，页面“产物”区域改为阶段数据。
5. 历史任务可能仍缺 `finished_at`，视图的 `duration_ms` 因此为 `null`；前端必须支持空值，不能再用 72 秒兜底。

---

## 8. 实现清单

- [x] `TaskStore` 增加 `get_task_view_bundle(task_id)`：一次取 task/context/subtasks/states，并带 `payload_bytes`、`context_bytes`。
- [x] `EvolutionService.get_view(task_id)`：组装 `members`、`storage`、`capabilities`，复用 `build_report_from_states`。
- [x] `build_report_from_states(..., generated_at=...)` 支持稳定观察时间。
- [x] `pipeline.py` 所有终态写 `finished_at`；`tasks/service.py` 的 rejected 分支同样处理。
- [x] `evaluate_package` 的 `candidate` 使用候选新版本，或在响应层明确以 aggregate 为准。
- [x] `router.py` 新增 `GET /tasks/{task_id}/view`，支持 `If-None-Match` 与 `304`。
- [x] 启用 gzip；返回 `Vary: Accept-Encoding`。
- [x] `list_tasks` 改为摘要查询，移除逐个 `get()`。
- [x] 前端把 `duration`、`bytesTotal`、`task_state 行数`、成员类型、ghost 任务、静态文案改为数据驱动。
- [x] 测试：完整五阶段 `200`、`304`、`404`、`duration_ms`、摘要分页。
- [ ] 失败任务缺阶段、字节数与 SQL 一致、无 N+1 的专项回归仍待补。

---

## 9. 响应示例

以下为 mock 任务的截断示例；payload 内部省略。

> 示例中的 `finished_at` 是按最后阶段 `evaluation.updated_at` 补出的观察时间，当前数据库里仍为 `null`；完成实现清单中的 `finished_at` 修复后由算法终态真实写入。`evaluation.candidate` 同样按修复后语义展示。

```json
{
  "schema_version": "evolution.task-view/1",
  "task": {
    "task_id": "mock-20261209044332",
    "status": "done",
    "created_at": "2026-12-09T04:43:32.799521+00:00",
    "started_at": "2026-12-09T04:43:32.803738+00:00",
    "finished_at": "2026-12-09T04:43:33.215620+00:00",
    "duration_ms": 412,
    "result_version": null,
    "error_code": null,
    "revision": 6
  },
  "context": {
    "ability": {
      "full_name": "ghrah-workbench.cutter-agent",
      "version": "0.6.6",
      "digest": "sha256:c7fdd0c4..."
    },
    "pool": {"count": 6},
    "members": [
      {"key": "cutting-tool-cam", "type": "skill"},
      {"key": "ontology_bind_requirement_task", "type": "operation"}
    ]
  },
  "context_meta": {
    "schema_version": 2,
    "revision": 1,
    "sha256": "sha256:...",
    "updated_at": "2026-12-09T04:43:32.799521+00:00"
  },
  "members": [
    {
      "key": "cutting-tool-cam",
      "type": "skill",
      "analysis": {"status": "succeeded", "records": 6, "rejected": 0},
      "synthesis": {"status": "succeeded", "patches": 2, "changed_files": 2}
    }
  ],
  "subtasks": [
    {
      "member_key": "cutting-tool-cam",
      "member_type": "skill",
      "status": "succeeded",
      "attempts": 1,
      "last_error": null,
      "updated_at": "2026-12-09T04:43:32.810038+00:00"
    }
  ],
  "stage_order": ["ingest", "analysis", "synthesis", "aggregate", "evaluation"],
  "stages": {
    "ingest": {
      "stage": "ingest",
      "status": "succeeded",
      "revision": 1,
      "schema_version": 2,
      "payload_bytes": 9136,
      "payload": {}
    },
    "analysis": {
      "stage": "analysis",
      "status": "succeeded",
      "revision": 2,
      "schema_version": 2,
      "payload_bytes": 10876,
      "payload": {}
    },
    "synthesis": {
      "stage": "synthesis",
      "status": "succeeded",
      "revision": 1,
      "schema_version": 2,
      "payload_bytes": 5414,
      "payload": {}
    },
    "aggregate": {
      "stage": "aggregate",
      "status": "succeeded",
      "revision": 2,
      "schema_version": 2,
      "payload_bytes": 2000,
      "payload": {}
    },
    "evaluation": {
      "stage": "evaluation",
      "status": "succeeded",
      "revision": 2,
      "schema_version": 2,
      "payload_bytes": 2331,
      "payload": {}
    }
  },
  "report": {
    "generated_at": "2026-12-09T04:43:33.215620+00:00",
    "status": "done",
    "decision": "manual_review",
    "summary": {
      "trajectories": 6,
      "records": 24,
      "changes": 4,
      "verification_ok": true
    }
  },
  "storage": {
    "measure": "UTF-8 JSON bytes; excludes SQLite page overhead",
    "rows": {"tasks": 1, "task_context": 1, "subtasks": 4, "task_state": 5},
    "bytes": {
      "context": 3704,
      "stages": {
        "ingest": 9136,
        "analysis": 10876,
        "synthesis": 5414,
        "aggregate": 2000,
        "evaluation": 2331
      },
      "stage_total": 29757,
      "context_plus_stages": 33461
    }
  },
  "capabilities": {
    "start": false,
    "retry": false,
    "cancel": false,
    "adopt": false,
    "rollback": false,
    "refresh": true,
    "download_artifacts": false
  },
  "etag": "\"sha256:...\""
}
```

`304` 响应：

```http
HTTP/1.1 304 Not Modified
ETag: "sha256:..."
Cache-Control: private, no-cache
```

无响应体。

---

## 10. 与现有 Demo 的差异

Demo 用于视觉验证，不应作为数据契约：

- 耗时 `1m 12s` 是占位；真实任务约 412 ms。
- “状态数据 29.3 KB”是估算；真实 context + stages 总量 33,461 B。
- `task_state 5 行`、成员类型 `skill`、两条 ghost 任务、Hero 文案是静态展示。
- 页面没有展示 `evaluation.candidate`，避免暴露当前 0.6.6 的字段缺陷；API 修好后可展示。

Demo 接入本接口时，只需要把 `D` 换成响应对象，并删除上述本地估算/兜底逻辑。