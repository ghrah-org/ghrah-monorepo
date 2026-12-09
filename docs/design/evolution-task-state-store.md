# Evolution 任务中间态与发布设计

> 实施设计（已实现）。本文只定义要做什么、怎么做；当前代码状态见
> `ghrah-subject/docs/evolution-storage-operations.md`。

## 1. 范围

本设计覆盖 Evolution 从创建任务到安装新 ability 版本的完整流程：

1. 任务公共上下文与五个阶段产出入 SQLite。
2. 五个阶段：`ingest`、`analysis`、`synthesis`、`aggregate`、`evaluation`。
3. 阶段之间用内存对象传参；数据库只用于持久化、查询和重启。
4. `analysis` 只读目标成员 `SKILL.md`；`synthesis` 先 P8 聚类，聚类完成后再 P10/P11 改写；`aggregate` 才复制 ability 包并生成新成员。
5. 最终产物是安装后的新 ability 版本和可查询的报告；任务不保留候选目录、轨迹包、成员快照。
6. 任务表与子任务、上下文、阶段记录支持双向查询。

不覆盖：

- ability 包格式和 `AbilityInstaller` 内部实现；
- 模型 prompt 的具体文本；
- 远端数据库部署；
- 跨进程分布式锁。

## 2. 总体流程

```text
create_task
  └─ 写 tasks + task_context
       ↓
ingest      读源 SQLite，P0、label、参与、留出集，建子任务
       ↓
analysis    按参与成员读目标 SKILL.md，P2/P3，产出 records/rejected
       ↓
synthesis   P8 聚类 → P10 提案 → P11 合并 → 内存应用，产出变更文件
       ↓
aggregate   生成新成员，复制基线其他成员，组装临时包，算版本和摘要
       ↓
evaluation  校验临时包，可选重放，决定 adopt/reject/manual_review
            adopt 时调 AbilityInstaller 安装新版本
       ↓
report      从五个阶段状态生成报告（不落盘）
```

### 2.1 阶段与当前算法实现的对应

| 设计阶段 | 当前实现 |
|---|---|
| `ingest` | `run_task`：轨迹重建、P0、label、participation、eval_split、子任务 |
| `analysis` | `run_analysis_stage`：按参与成员做 P2/P3、`gate_records` |
| `synthesis` | `run_synthesis_stage`：P8、P10、P11、`apply_patches` |
| `aggregate` | `build_release_stage` + `create_ability_version`：生成临时完整包 |
| `evaluation` | `evaluate_package` + `install_package`：校验、重放、决策、安装 |

P8 聚类是 `synthesis` 的第一步，不是独立阶段。P10/P11 只在 P8 产出 clusters 后执行。

### 2.2 阶段对象

```python
@dataclass(frozen=True)
class IngestState:
    status: str
    error_code: str | None
    goals: tuple[GoalSnapshot, ...]
    labels: tuple[LabelSnapshot, ...]
    participation: ParticipationState
    eval_split: EvalSplitState
    summary: IngestSummary


@dataclass(frozen=True)
class AnalysisState:
    members: tuple[MemberAnalysis, ...]
    summary: AnalysisSummary


@dataclass(frozen=True)
class SynthesisState:
    members: tuple[MemberSynthesis, ...]
    summary: SynthesisSummary


@dataclass(frozen=True)
class AggregateState:
    status: str
    ability: AggregateAbility
    members: tuple[MemberChange, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class EvaluationState:
    verification: VerificationResult
    eval_set: EvalSetResult
    model_alignment: ModelAlignment
    cases: tuple[EvaluationCase, ...]
    ablation: AblationResult
    summary: EvaluationSummary
    decision: str
    install: InstallResult | None
    error: str | None
```

正常路径：

```python
context = store.get_context(task_id).context
ingest = run_ingest(context, judges)
store.record_stage(task_id, "ingest", ingest)

analysis = run_analysis(context, ingest, judges, store)
store.record_stage(task_id, "analysis", analysis)

synthesis = run_synthesis(context, ingest, analysis, judges)
store.record_stage(task_id, "synthesis", synthesis)

aggregate = run_aggregate(context, synthesis)
store.record_stage(task_id, "aggregate", aggregate)

evaluation = run_evaluation(context, ingest, synthesis, aggregate, judges)
store.record_stage(task_id, "evaluation", evaluation)

report = build_report(store.get_task_bundle(task_id))
```

### 2.3 资产读取矩阵

| 阶段 | 读 `SKILL.md` | 读 `references` | 复制 ability 包 | 改成员文件 |
|---|---|---|---|---|
| `ingest` | 否 | 否 | 否 | 否 |
| `analysis` | 是，目标成员 | 否 | 否 | 否 |
| `synthesis` | P8 不读；P10 读 | P10/P11 可读 | 否 | 内存中 |
| `aggregate` | 否 | 否 | 是，临时包 | 临时包内 |
| `evaluation` | 否 | 否 | 否 | 否 |

## 3. 存储模型

### 3.1 数据库

```text
<evolution-root>/
  evolution.db
```

连接设置：

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

schema 版本写入 `PRAGMA user_version`，本设计为 `2`。

### 3.2 表结构

```sql
CREATE TABLE tasks (
    task_id         TEXT PRIMARY KEY,
    status          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    running_since   TEXT,
    result_version  TEXT,
    error_code      TEXT,
    error_detail    TEXT,
    revision        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE task_context (
    task_id         TEXT PRIMARY KEY,
    schema_version  INTEGER NOT NULL,
    context_json    TEXT NOT NULL,
    context_sha256  TEXT NOT NULL,
    revision        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE TABLE subtasks (
    task_id       TEXT NOT NULL,
    member_key    TEXT NOT NULL,
    member_type   TEXT NOT NULL,
    member_sha256 TEXT NOT NULL,
    status        TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (task_id, member_key),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE TABLE task_state (
    task_id          TEXT NOT NULL,
    stage            TEXT NOT NULL,
    status           TEXT NOT NULL,
    revision         INTEGER NOT NULL,
    schema_version   INTEGER NOT NULL,
    payload_json     TEXT NOT NULL,
    payload_sha256   TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (task_id, stage),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX idx_subtasks_task ON subtasks(task_id);
CREATE INDEX idx_subtasks_member ON subtasks(member_key);
CREATE INDEX idx_task_state_task ON task_state(task_id);
CREATE INDEX idx_task_state_stage_status ON task_state(stage, status);
```

状态枚举：

```text
tasks.status:
  created | queued | ingesting | analyzing | running
  | aggregating | evaluating | done | rejected | failed

subtasks.status:
  pending | running | succeeded | failed | skipped

task_state.stage:
  ingest | analysis | synthesis | aggregate | evaluation

task_state.status:
  running | succeeded | failed | skipped
```

`analysis` 和 `synthesis` 都在 `tasks.status=running` 下执行；`aggregate` 切到 `aggregating`，`evaluation` 切到 `evaluating`。

CAS：

```sql
UPDATE tasks SET status = ?, revision = revision + 1
WHERE task_id = ? AND revision = ?;
```

### 3.3 `task_context`

`task_context` 保存任务公共输入；任务开始执行后只读。`tasks` 只承担任务管理。

```json
{
  "schema_version": 2,
  "ability": {
    "full_name": "ghrah-workbench.cutter-agent",
    "version": "0.6.6",
    "digest": "sha256:...",
    "package_root": "D:/DSHWorkSpace/jiuxia-import/ability/ghrah-workbench/cutter-agent/0.6.6"
  },
  "check_report": {
    "admissible_for_evolution": true,
    "sha256": "sha256:..."
  },
  "pool": {
    "count": 14,
    "sha256": "sha256:...",
    "refs": []
  },
  "sources": [
    {
      "kind": "sqlite",
      "project_id": null,
      "path": "D:/.../sessions.db",
      "sha256": "sha256:..."
    }
  ],
  "selections": [],
  "label_snapshot": {
    "as_of": "2026-12-08T07:22:55+00:00",
    "sha256": "sha256:...",
    "count": 0
  },
  "members": [
    {
      "key": "cutting-tool-requirement",
      "type": "skill",
      "member_sha256": "sha256:..."
    }
  ],
  "mode": "full",
  "model": {
    "provider": "openai-compatible",
    "name": "deepseek-v4.1-flash-1017"
  },
  "install_root": "D:/codeWorkSpace/evolution-standalone/work/ability",
  "options": {
    "bump": "patch",
    "builtin": false,
    "auto_adopt": true,
    "evaluation": "verification-only",
    "baseline_model": "unknown"
  }
}
```

字段：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `schema_version` | int | 是 | 本设计为 2 |
| `ability.full_name` | str | 是 | ability 完整名 |
| `ability.version` | str | 是 | 基线版本 |
| `ability.digest` | str | 是 | 基线整树摘要 |
| `ability.package_root` | str | 是 | 基线目录，只读 |
| `check_report` | object | 是 | 准入报告摘要 |
| `pool.count` | int | 是 | 冻结轨迹数 |
| `pool.sha256` | str | 是 | 轨迹引用摘要 |
| `pool.refs` | object[] | 是 | `traj_id/session_id/branch_id/start_node_id/end_node_id` |
| `sources` | object[] | 是 | 一个或多个源 SQLite |
| `selections` | object[] | 否 | 跨 project 选择 |
| `label_snapshot.as_of` | str | 是 | label 冻结时间 |
| `label_snapshot.sha256` | str | 是 | 外部 label 摘要 |
| `label_snapshot.count` | int | 是 | 外部 label 条数 |
| `members` | object[] | 是 | 基线成员 key/type/member_sha256 |
| `mode` | str | 是 | `full` / `ingest` |
| `model.provider` | str | 是 | 模型提供方 |
| `model.name` | str | 是 | 模型名 |
| `install_root` | str | 是 | 安装根 |
| `options.bump` | str | 是 | `patch` / `minor` / `major` |
| `options.builtin` | bool | 是 | 是否内置能力 |
| `options.auto_adopt` | bool | 是 | 校验通过后是否自动 adopt |
| `options.evaluation` | str | 是 | `verification-only` / `replay` |
| `options.baseline_model` | str | 是 | 基线轨迹使用的模型 |

### 3.4 阶段 payload

#### `ingest`

```json
{
  "schema_version": 2,
  "status": "ok",
  "error_code": null,
  "goals": [],
  "labels": [],
  "participation": {
    "members": [],
    "summary": {}
  },
  "eval_split": {},
  "summary": {
    "total": 0,
    "included": 0,
    "excluded": 0,
    "needs_review": 0,
    "labels_final": 0
  }
}
```

`goals[]`：

| 字段 | 类型 |
|---|---|
| `traj_id` | str |
| `session_id` | str |
| `relevant` | bool |
| `main_goal` | str |
| `task_type` | str |
| `confidence` | str |
| `reason` | str / null |
| `evidence_turns` | int[] |
| `rationale` | str |
| `model` | str / null |
| `prompt_version` | str |
| `filter_status` | str |

`labels[]`：

| 字段 | 类型 |
|---|---|
| `traj_id` | str |
| `session_id` | str |
| `label.status` | str，`pass` / `fail` |
| `label.basis` | str |
| `label.confidence` | str |
| `label.failure_mode` | str / null |
| `label.state` | str |
| `label.conflict` | bool |
| `label.evidence` | object[] |
| `segments` | object[]，`index/start_turn/end_turn/kind/feedback` |

`participation.members[]`：

| 字段 | 类型 |
|---|---|
| `key` | str |
| `type` | str |
| `member_sha256` | str |
| `participating_trajectories` | int |
| `participating_traj_ids` | str[] |
| `evidence` | object，`loaded/called/failed/run_script` |
| `confidence` | str |
| `evolvable` | bool |
| `status` | str |
| `reason` | str / null |
| `subtask_id` | str / null |

`participation.summary`：`participating`、`evolvable`、`skipped`。

`eval_split`：

| 字段 | 类型 |
|---|---|
| `set_id` | str |
| `group_by` | str |
| `rule` | str |
| `eval_ids` | str[] |
| `eval_session_ids` | str[] |
| `per_task_type` | object，`task_type -> {eval, train}` |
| `label_basis_mix` | object |
| `coverage_gap` | str[] |
| `sha256` | str |

`ingest.summary`：

| 字段 | 类型 |
|---|---|
| `total` / `included` / `excluded` / `needs_review` | int |
| `excluded_ratio` | float |
| `threshold` | float |
| `status` | str |
| `error_code` | str / null |
| `models` | str[] |
| `prompt_versions` | str[] |
| `labels_final` | int |

#### `analysis`

```json
{
  "schema_version": 2,
  "members": [],
  "summary": {
    "records": 0,
    "rejected": 0
  }
}
```

`members[]`：

| 字段 | 类型 |
|---|---|
| `member_key` | str |
| `status` | str，`succeeded` / `failed` / `skipped` |
| `error` | str / null |
| `records` | `AnalysisRecord[]` |
| `rejected` | object[] |

`AnalysisRecord` 字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `record_id` | str | `<traj_id>__<member_key>` |
| `traj_id` | str | 轨迹 id |
| `member_key` | str | 成员 key |
| `role` | str | `failure` / `success` |
| `label` | object | `status`、`basis`、`confidence` |
| `failure_causes` | object[] | `title`、`content`、`evidence_turns` |
| `failure_memory` | object[] | 经验教训，最多 3 条 |
| `lean_path` | object[] | `{turn, action}`，严格递增 |
| `success_memory` | object[] | 成功经验 |
| `novel_knowledge` | object[] | 新知识 |
| `out_of_scope` | bool | 是否超出成员范围 |
| `scope_note` | str / null | 范围说明 |

`rejected[]`：`record_id`、`reasons`（V1–V8）。

#### `synthesis`

```json
{
  "schema_version": 2,
  "members": [],
  "summary": {
    "clusters": 0,
    "proposed": 0,
    "applied": 0,
    "rejected": 0,
    "members_changed": 0
  }
}
```

`members[]`：

| 字段 | 类型 |
|---|---|
| `member_key` | str |
| `status` | str，`succeeded` / `no_patch` / `failed` |
| `error` | str / null |
| `clusters` | `Cluster[]` |
| `proposed` | int |
| `applied` | `AppliedPatch[]` |
| `rejected` | `RejectedPatch[]` |
| `patch_changes` | int |
| `changed_files` | object，`relative_path -> text` |

`Cluster`：

| 字段 | 类型 |
|---|---|
| `cluster_id` | str |
| `member_key` | str |
| `title` | str |
| `mechanism` | str |
| `count` | int |
| `record_ids` | str[] |
| `evidence_turns` | int[] |
| `representative` | str |
| `basis` | str，`model` / `fallback` |

`AppliedPatch`：`file`、`op`、`rationale`；不存 `before`/`after`。

`RejectedPatch`：`patch`（`file/op`）、`reason`。

`changed_files` 只存文本变更，不存 DXF/PNG 等二进制资产。

#### `aggregate`

```json
{
  "schema_version": 2,
  "status": "ready",
  "ability": {
    "full_name": "ghrah-workbench.cutter-agent",
    "base_version": "0.6.6",
    "new_version": "0.6.7",
    "package_digest": "sha256:..."
  },
  "members": [],
  "warnings": []
}
```

`status`：`ready` / `no_patch`。

`members[]`：

| 字段 | 类型 |
|---|---|
| `member_key` | str |
| `files_changed` | str[] |
| `files_added` | str[] |
| `files_removed` | str[] |
| `patch_changes` | int |
| `member_digest` | str |

`warnings`：`str[]`，来自 `create_ability_version(lenient=True)`。

#### `evaluation`

```json
{
  "schema_version": 2,
  "verification": {
    "ok": true,
    "checks": [],
    "violations": [],
    "digest": "sha256:..."
  },
  "eval_set": {
    "set_id": "",
    "sha256": "",
    "group_by": "session_id",
    "label_snapshot_sha256": "",
    "positives": 0,
    "negatives_by_cluster": {},
    "label_basis_mix": {},
    "not_replayable": true
  },
  "model_alignment": {
    "baseline_model": "unknown",
    "used_model": "unknown",
    "aligned": false,
    "mismatch_cases": []
  },
  "cases": [],
  "ablation": {
    "cached": false,
    "step_ratio_s1_median": null,
    "step_ratio_s0_median": null,
    "ablation_output_delta": null,
    "cases": []
  },
  "summary": {
    "regression_count": 0,
    "flaky_count": 0,
    "fixed_clusters": [],
    "unfixed_clusters": [],
    "step_delta_median": null,
    "budget_stopped": true,
    "t1_ok": true,
    "t1_violations": []
  },
  "decision": "manual_review",
  "install": null,
  "error": null
}
```

`cases[]`：`traj_id`、`kind`、`label_basis`、`baseline_ok`、`candidate_ok`、`steps`、`produced_output`、`violation_before`、`violation_after`、`step_delta`、`compare_verdict`、`flaky`。

`install`：`installed`、`full_name`、`version`、`root`、`package_digest`、`already_installed`。

`decision`：`adopt` / `reject` / `manual_review`。

### 3.5 payload 约束

1. 不存 ability 文件内容、补丁 `before`/`after`、成员全量快照。
2. 不存轨迹全文、工具调用日志；`segments` 只存轮次摘要。
3. `synthesis.changed_files` 只存文本变更；二进制资产不进入 state。
4. `aggregate` 不存临时包路径；临时包只在当前进程内使用。
5. `evaluation` 不存候选目录清单。
6. `task_context` 开始执行后不可变；变更输入必须新建任务。
7. 报告不单独入表，由 `GET /report` 从五阶段状态生成。

## 4. 阶段实现

### 4.1 创建任务

`create_task`：

1. 解析 `selections` 或多个 `sources`，生成 `pool.refs`。
2. 计算每个源的 `sha256` 和 `pool.sha256`。
3. 校验准入报告 `admissible_for_evolution`。
4. 冻结外部 label 快照 `label_snapshot`。
5. 组装 `TaskContext`，写入 `tasks` + `task_context`。
6. 状态置 `created`。

不写 `task.json`、`label_snapshot.json` 或任务目录。

### 4.2 `ingest`

输入：`TaskContext`、源 SQLite。

步骤：

1. 状态 `ingesting`，`begin_stage("ingest")`。
2. 按 `pool.refs` 从每个源 SQLite 重建轨迹；轨迹只在内存，不写 `trajectories/`。
3. P0：`identify_goals()` 返回 `GoalFilterReport`，不写 `goal.json`、`relevance.jsonl`、`excluded.jsonl`。
4. 分支：
   - `no_included`：`tasks.status=rejected`，`error_code=E-CFG-002`，`IngestState.status=rejected`，结束。
   - `manual_review`：`tasks.status=rejected`，`error_code=E-FILTER-001`，结束。
5. 规则 label；`label_judge` 不为空时只把 `unknown` 送模型；模型仍无法定性的轨迹丢弃。
6. `label_judge` 为空时保留规则 `unknown`，继续参与后续分析。
7. 用最终 labels 过滤 `included` 和 `eval_records`。
8. `build_participation()`。
9. 无 `evolvable` 成员：`tasks.status=rejected`，`error_code=no_evolvable_member`，结束。
10. `build_eval_split()`。
11. 对 `evolvable && participating_trajectories > 0` 的成员建 `subtasks`，`status=pending`。
12. 状态 `running`，`record_stage("ingest", IngestState)`。

`IngestState` 写入 goals、labels、participation、eval_split、summary、status/error_code。

禁止：

- 写 `trajectories/`、`goal.json`、`relevance.jsonl`、`excluded.jsonl`、`labels/records.json`、`participation.json`、`eval_split.json`、`label_snapshot.json`；
- 写 `members/`。

### 4.3 `analysis`

输入：`TaskContext`、`IngestState`、子任务。

步骤：

1. `begin_stage("analysis")`。
2. 遍历 `IngestState.participation.members` 中 `evolvable && participating_trajectories > 0` 的成员。
3. 子任务从 `pending` 置 `running`。
4. 按 `participating_traj_ids` 从源 SQLite 重建轨迹。
5. 读基线 `skills/<member_key>/SKILL.md`，UTF-8，截断到 12000 字符，作为 `member_text`。
6. 对每条轨迹调 P2（失败）或 P3（成功）；`unknown` 跳过。
7. `gate_records()` 过滤 V1–V8；通过进 `records`，拒绝进 `rejected`。
8. 成员成功：子任务 `succeeded`；成员异常：子任务 `failed`，记录 `last_error`，继续处理其他成员。
9. 汇总 `AnalysisState`，`record_stage("analysis")`。

禁止：

- 写 `members/<key>/records.json`、`result.json`、`patch/`；
- 把 `member_text` 写入 `task_state`；
- 读 `references/` 全文或二进制资产。

### 4.4 `synthesis`

输入：`TaskContext`、`AnalysisState`。

步骤：

1. `begin_stage("synthesis")`。
2. 对每个有 records 的成员执行 P8 聚类。
3. P8 失败或未注入时，回退 `cluster_records()`。
4. `_sanitize_clusters()` 过滤不存在的 record id 和重复 id。
5. `_fill_uncovered_clusters()` 用 fallback 补齐未覆盖 records。
6. 得到 `clusters` 后，才读目标成员 `SKILL.md` 作为 P10 的 `member_text`。
7. 有 `patch_reducer`：
   - 每个 cluster 调 P10，收集全部提案；
   - 调 P11 `reduce` 合并；
   - `apply_patches()` 一次性施加。
8. 无 `patch_reducer`：
   - 按 cluster 顺序调 P10；
   - 每个 cluster 基于已修改的 `SKILL.md` 重新取锚点；
   - 逐次 `apply_patches()`。
9. 补丁校验：
   - 只允许 `SKILL.md` 和 `references/*.md`；
   - 路径不含 `..`；
   - `replace` / `insert` 锚点唯一；
   - `create` 只允许 `references/*.md`，且必须同时修改 `SKILL.md`。
10. 计算 `changed_files`：只保存最终文本与基线的差异；二进制资产不读入。
11. 成员状态：`succeeded`（`patch_changes > 0`）/ `no_patch`（0）/ `failed`（异常）。
12. 汇总 `SynthesisState`，`record_stage("synthesis")`。

禁止：

- 写 `records.json` 的 `clusters`；
- 写 `patch/files`、`changes.json`、`result.json`；
- 复制 ability 包。

### 4.5 `aggregate`

输入：`TaskContext`、`SynthesisState`。

步骤：

1. 状态 `aggregating`，`begin_stage("aggregate")`。
2. 收集所有 `changed_files`；为空则 `AggregateState.status=no_patch`，任务 `rejected`、`error_code=no_patch`，结束。
3. 校验基线 `ability.digest` 与当前目录摘要一致。
4. 在 `<install_root>/.evolution-build-<task_id>-<uuid>/` 创建临时包：
   - 复制基线包（保留 DXF/PNG 等二进制资产）；
   - 对每个目标成员写入 `changed_files`；
   - 删除目标成员中被移除的文本文件；
   - 其他成员原样保留。
5. 调 `render_document()` / `write_definition()` 重生成 `ability.yaml`，版本按 `bump` 递增。
6. 计算包摘要。
7. 汇总 `AggregateState`，`record_stage("aggregate")`。
8. 把临时包路径放在内存对象 `AggregateArtifact` 中传给 `evaluation`；state 不存路径。

`AggregateState` 只存版本、摘要、成员变更、warnings，不存文件内容。

### 4.6 `evaluation`

输入：`TaskContext`、`IngestState`、`SynthesisState`、`AggregateState`、临时包。

步骤：

1. 状态 `evaluating`，`begin_stage("evaluation")`。
2. `verify_candidate(temp, baseline_root=base)`。
3. 校验失败：`decision=reject`，不安装。
4. `options.evaluation=replay`：
   - 按 `eval_split.eval_ids` 从源 SQLite 重建轨迹；
   - 只重放 `labels` 中有最终 label 的轨迹；
   - `replay.replay()` 的 `candidate_root=temp`；
   - `decide_from_cases()`：有回归 `reject`，有修复 `adopt`，否则 `manual_review`。
5. `options.evaluation=verification-only`：
   - `cases=[]`，`not_replayable=true`；
   - `decision=adopt` 当 `verification.ok && auto_adopt`，否则 `manual_review`。
6. `decision=adopt` 且 `auto_adopt=true`：
   - `AbilityInstaller.install(temp)`；
   - 同版本同摘要：跳过，`already_installed=true`；
   - 同版本不同摘要：拒绝，`decision=reject`。
7. `decision=reject`：任务 `rejected`。
8. `decision=manual_review`：任务 `done`，不安装。
9. `decision=adopt` 且安装成功：任务 `done`，`result_version=version`。
10. 汇总 `EvaluationState`，`record_stage("evaluation")`。
11. `finally` 清理临时包。

`evaluation` payload 必须包含：

- `verification`：`ok/checks/violations/digest`；
- `eval_set`：`set_id/sha256/group_by/label_snapshot_sha256/positives/negatives_by_cluster/label_basis_mix/not_replayable`；
- `model_alignment`：`baseline_model/used_model/aligned/mismatch_cases`；
- `cases`：逐案 `baseline_ok/candidate_ok/steps/compare_verdict/flaky`；
- `ablation`：`cached/step_ratio_s1_median/step_ratio_s0_median/ablation_output_delta/cases`；
- `summary`：`regression_count/flaky_count/fixed_clusters/unfixed_clusters/step_delta_median/budget_stopped/t1_ok/t1_violations`；
- `decision`、`install`、`error`。

### 4.7 报告

`build_report(bundle)` 从 `TaskBundle` 生成，不落盘、不占 `task_state`：

1. 从 `ingest` 取 `goal_report`、`participation`、`eval_split`。
2. 从 `analysis` 取 records；汇总 `failure_causes`/`failure_memory` 去重，最多 100 条。
3. 从 `synthesis` 取每个成员的 `proposed/applied/rejected/patches`。
4. 从 `aggregate` 取版本、摘要、成员变更。
5. 从 `evaluation` 取 verification、decision、install、cases。
6. 生成 `report`：

| 字段 | 类型 |
|---|---|
| `task_id` | str |
| `generated_at` | str |
| `mode` | str |
| `status` | str |
| `decision` | str |
| `ability.full_name/version/digest` | str |
| `summary.trajectories/included/excluded/needs_review` | int |
| `summary.participating/evolvable` | int |
| `summary.records/changes` | int |
| `summary.verification_ok` | bool |
| `summary.eval_cases` | int |
| `summary.eval_set` | str |
| `problems` | object[] |
| `changes` | object[] |
| `verification` | object |
| `version.base_version/candidate_version/candidate_digest` | str |
| `version.adopted/installed_version/installed_root` | bool/str |
| `notices` | str[] |
| `error` | str / null |

报告分支：

- `ingest` 模式：`status=done`，`decision=done`，notice 说明只完成前半段。
- P0 拒绝：`status=rejected`，`decision=rejected`。
- `no_patch`：`status=rejected`，`decision=no_patch`。
- 取消：`status=rejected`，`decision=cancelled`。
- 异常：`status=failed`，`decision=failed`，`error` 写异常文本。

## 5. `TaskStore`

### 5.1 任务管理

```python
class TaskStore:
    def create_task(self, record: TaskRecord, context: Mapping[str, object]) -> TaskRecord: ...
    def get_task(self, task_id: str) -> TaskRecord: ...
    def list_tasks(self, *, status: str | None = None) -> list[TaskRecord]: ...
    def update_task(self, task_id: str, **fields: object) -> TaskRecord: ...
    def enqueue_task(self, task_id: str, *, queued_at: str) -> bool: ...
    def claim_task(self, task_id: str, *, started_at: str) -> bool: ...
    def reset_failed_task(self, task_id: str, *, reset_at: str) -> bool: ...
```

### 5.2 上下文

```python
def get_context(self, task_id: str) -> TaskContextRecord: ...
def update_context(
    self,
    task_id: str,
    context: Mapping[str, object],
    *,
    expected_revision: int | None = None,
) -> TaskContextRecord: ...
```

`update_context` 只允许 `tasks.status=created`；其他状态抛 `TaskStateError`。

### 5.3 阶段状态

```python
def begin_stage(self, task_id: str, stage: str, *, started_at: str) -> StateRecord: ...
def record_stage(
    self,
    task_id: str,
    stage: str,
    payload: Mapping[str, object],
    *,
    expected_revision: int | None = None,
) -> StateRecord: ...
def fail_stage(self, task_id: str, stage: str, error: str) -> StateRecord: ...
def get_state(self, task_id: str, stage: str) -> StateRecord | None: ...
def list_states(self, task_id: str) -> list[StateRecord]: ...
def delete_states(self, task_id: str, *, from_stage: str | None = None) -> int: ...
```

`record_stage`：

1. JSON 序列化：`ensure_ascii=False`、`sort_keys=True`、紧凑分隔符。
2. 计算 `payload_sha256`。
3. 事务内读 `revision`；有 `expected_revision` 时 CAS。
4. `INSERT ... ON CONFLICT(task_id, stage) DO UPDATE`。

### 5.4 子任务

```python
def create_subtask(self, **fields: object) -> SubtaskRecord: ...
def list_subtasks(self, task_id: str) -> list[SubtaskRecord]: ...
def get_subtask(self, task_id: str, member_key: str) -> SubtaskRecord: ...
def update_subtask(self, task_id: str, member_key: str, **fields: object) -> SubtaskRecord: ...
```

### 5.5 互查

```python
@dataclass(frozen=True)
class TaskBundle:
    task: TaskRecord
    context: TaskContextRecord
    subtasks: tuple[SubtaskRecord, ...]
    states: tuple[StateRecord, ...]


@dataclass(frozen=True)
class SubtaskView:
    task: TaskRecord
    subtask: SubtaskRecord


@dataclass(frozen=True)
class StateView:
    task: TaskRecord
    state: StateRecord


def get_task_bundle(self, task_id: str) -> TaskBundle: ...
def get_subtask_view(self, task_id: str, member_key: str) -> SubtaskView: ...
def get_state_view(self, task_id: str, stage: str) -> StateView: ...
def list_tasks_by_member(self, member_key: str) -> list[TaskRecord]: ...
def list_tasks_by_stage(self, stage: str, *, status: str | None = None) -> list[TaskRecord]: ...
```

查询 SQL：

```sql
SELECT * FROM tasks WHERE task_id = ?;
SELECT * FROM task_context WHERE task_id = ?;
SELECT * FROM subtasks WHERE task_id = ? ORDER BY member_key;
SELECT * FROM task_state WHERE task_id = ? ORDER BY stage;
```

反查：

```sql
SELECT t.* FROM tasks t
JOIN subtasks s ON s.task_id = t.task_id
WHERE s.task_id = ? AND s.member_key = ?;

SELECT t.* FROM tasks t
JOIN task_state st ON st.task_id = t.task_id
WHERE st.task_id = ? AND st.stage = ?;

SELECT DISTINCT t.* FROM tasks t
JOIN subtasks s ON s.task_id = t.task_id
WHERE s.member_key = ?
ORDER BY t.created_at DESC;

SELECT DISTINCT t.* FROM tasks t
JOIN task_state st ON st.task_id = t.task_id
WHERE st.stage = ? AND st.status = ?
ORDER BY t.created_at DESC;
```

## 6. 服务与 API

### 6.1 创建任务

`POST /tasks` 请求：

```json
{
  "ability_full_name": "ghrah-workbench.cutter-agent",
  "ability_root": "D:/.../0.6.6",
  "source_ref": "D:/.../sessions.db",
  "install_root": "D:/.../work/ability",
  "mode": "full",
  "model": {"provider": "openai-compatible", "name": "deepseek-v4.1-flash-1017"},
  "options": {"bump": "patch", "auto_adopt": true, "evaluation": "verification-only"}
}
```

### 6.2 查询

```text
GET  /tasks?status=&member_key=&stage=&stage_status=
GET  /tasks/{task_id}
GET  /tasks/{task_id}/context
GET  /tasks/{task_id}/subtasks
GET  /tasks/{task_id}/subtasks/{member_key}
GET  /tasks/{task_id}/stages
GET  /tasks/{task_id}/stages/{stage}
GET  /tasks/{task_id}/report
POST /tasks/{task_id}/report/export
```

`GET /tasks/{task_id}` 返回 `TaskBundle`：

```json
{
  "task": {},
  "context": {},
  "subtasks": [],
  "states": []
}
```

`GET /tasks/{task_id}/subtasks/{member_key}` 和 `GET /tasks/{task_id}/stages/{stage}` 都返回父任务摘要：

```json
{
  "task": {},
  "subtask": {}
}
```

### 6.3 控制

```text
POST /tasks/{task_id}/start
POST /tasks/{task_id}/run
POST /tasks/{task_id}/retry
POST /tasks/{task_id}/cancel
POST /tasks/{task_id}/adopt
POST /tasks/{task_id}/rollback
GET  /tasks/{task_id}/events
```

- `start`：`created → queued`，worker 领取。
- `run`：手动同步执行一次已领取任务。
- `retry`：只允许 `failed`；删除失败阶段及其后的 state，清 `error_*`，重新入队。
- `cancel`：设置取消信号；worker 在阶段边界检查；取消后写 `evaluation` state（`error=cancelled`）。
- `adopt`：`decision=manual_review` 且包已生成时，人工触发安装。
- `rollback`：卸载已安装版本，任务 `rejected`，`error_code=rolled_back`。
- `events`：SSE 推送阶段状态变化。

`rollback` 从 `task_context.ability.full_name` 取能力名，从 `tasks.result_version` 取已安装版本。

### 6.4 删除接口

删除：

- `artifact_path()`；
- 任务目录 `artifacts` / `candidate_files` 列表；
- 基于目录的 `list_tasks`、`claim_next`、`recover_orphans`。

## 7. 服务与 worker 改造

`EvolutionService`：

1. `list_tasks` 改为 `TaskStore.list_tasks` + `task_context` 联查。
2. `get` 改为 `TaskStore.get_task_bundle`。
3. `start` 使用 `enqueue_task` / `claim_task`，后台线程执行 `run_task_end_to_end`。
4. `_run_sync` 从 `task_context` 读模型、模式、install_root；不再读 `api_request.json`。
5. `retry` 使用 `delete_states`，不删目录。
6. `recover_orphans` 用 `running_since` 和 `tasks.status` 恢复，不扫目录。
7. `ingest` 模式只执行 `ingest`，状态置 `done`，报告 `mode=ingest`。

Worker：

```text
claim_task
  -> begin_stage("ingest")     -> run_ingest
  -> begin_stage("analysis")   -> run_analysis
  -> begin_stage("synthesis")  -> run_synthesis
  -> begin_stage("aggregate")  -> run_aggregate
  -> begin_stage("evaluation") -> run_evaluation
  -> update_task(done/rejected/failed)
```

每个阶段成功写 `record_stage`；异常写 `fail_stage`、`tasks.error_*`、`tasks.status=failed`。

## 8. 迁移

### 8.1 旧任务导入

1. `task.json` → `task_context.context_json`。
2. 旧 `evolution.db` 的 `tasks` / `subtasks` → 新表。
3. `ingest/goal_report.json`、`labels/records.json`、`participation.json`、`eval_split.json` → `task_state["ingest"]`。
4. `members/*/records.json` → `task_state["analysis"]`。
5. `members/*/patch/changes.json` + `patch/files` → `task_state["synthesis"]` 的 `changed_files`。
6. `delta.yaml` → `task_state["aggregate"]`。
7. `evaluation.yaml` + `adoption.json` → `task_state["evaluation"]`。
8. 不导入 `candidate/`、`trajectories/`、`members/patch/files` 的二进制资产。
9. 旧任务标记 `imported=true`，只读。

### 8.2 新任务

新任务只写 `evolution.db`，不创建任务目录。

### 8.3 清理

- 旧任务目录归档；
- 删除每任务 `evolution.db` 的读写路径；
- 删除 `candidate/`、`trajectories/`、`members/` 相关代码分支。

## 9. 文件与模块改造清单

| 文件 | 改动 |
|---|---|
| `core/tasks/store.py` | 全局 DB、四张表、外键/索引、上下文、阶段 CAS、互查 |
| `core/domain/models.py` | `TaskContext`、`StateRecord`、`TaskBundle`、`SubtaskView`、`StateView`、阶段枚举 |
| `core/tasks/service.py` | `create_task` 写 context；`run_ingest` 返回对象；删除 outcomes 文件写入 |
| `core/ingest/goals.py` | `identify_goals` 返回报告，不写 goal/relevance/excluded |
| `core/ingest/labeling.py` | `derive_labels` 返回 records，不写 `records.json` |
| `core/ingest/participation.py` | 返回对象，不写 `participation.json` |
| `core/members/analysis.py` | 读目标 `SKILL.md`，返回 records；删除 `records.json`/`result.json` 写入 |
| `core/patches/synthesis.py` | P8/P10/P11 全内存；返回 `SynthesisState`；删除 `patch/files` 写入 |
| `core/release/aggregate.py` | 从 `changed_files` 组装临时包；不写 candidate；返回 `AggregateState` |
| `core/release/evaluation.py` | 接收临时包；返回 `EvaluationState`；不写 evaluation.yaml |
| `core/release/adoption.py` | `adopt_task` 接收临时包；保留 `rollback_task` |
| `core/tasks/report.py` | 从 `TaskBundle` 生成报告，不写 report.json |
| `core/tasks/pipeline.py` | 五阶段对象传递；不拼路径 |
| `evolution/service.py` | API 查询/控制改为 `TaskStore`；删除 artifact 下载；补 `/start`、`/run`、`/adopt`、`/rollback`、`/events` |
| `ghrah-subject/tests/evolution/**` | 按新契约重写存储、阶段、端到端测试 |

## 10. 验收标准

### 10.1 存储

- 新任务执行后，任务根下没有 `tasks/<task_id>/` 目录。
- `tasks` 只有任务管理字段；ability、source、install_root 在 `task_context`。
- 一个任务恰好 1 行 `task_context`、5 行 `task_state`（成功路径）。
- `task_state` 中不出现 `SKILL.md` 正文、patch `before/after`、DXF/PNG。
- 删除 `tasks` 行会级联删除 context、subtasks、states。

### 10.2 阶段

- `ingest`：P0 的 `no_included`、`manual_review`、`no_evolvable_member` 分支都写 `IngestState` 并结束。
- `analysis`：读目标 `SKILL.md`，不写 `members/`；单成员失败不阻断其他成员。
- `synthesis`：P8 失败回退；P10 只在 P8 后执行；无 P11 时逐 cluster 重取锚点；写 `changed_files`。
- `aggregate`：无变更时 `no_patch`；有变更时生成临时包，保留二进制资产；不写 candidate。
- `evaluation`：校验失败不安装；`auto_adopt` 只在 verification-only 生效；replay 有回归不安装；临时包清理。
- 报告可从 `TaskBundle` 生成，覆盖 `ingest`、P0 拒绝、`no_patch`、取消、异常分支。

### 10.3 互查

- `get_task_bundle(task_id)` 返回 task、context、subtasks、states。
- `get_subtask_view(task_id, member_key)` 返回父任务。
- `get_state_view(task_id, stage)` 返回父任务。
- `list_tasks_by_member(member_key)` 返回相关任务。
- `list_tasks_by_stage("evaluation", status="failed")` 返回失败任务。

### 10.4 恢复

- 在 `synthesis` 后中断，重启从 `aggregate` 继续，不重跑 `ingest`/`analysis`/`synthesis`。
- `aggregate` 成功但 `evaluation` 未执行时，从 `synthesis.changed_files` 重建临时包。
- `evaluation` 成功但状态写失败时，按版本 + 摘要识别已安装，不重复安装。
- 基线摘要变化时，`aggregate` 拒绝执行。

### 10.5 安装

- 新 ability 版本安装到 `<install_root>/<namespace>/<name>/<version>/`。
- 新成员 `member_key` 不变，其他成员内容与基线一致。
- `rollback` 能卸载 `tasks.result_version`，任务回到 `rejected`。
- 报告可通过 API 查询；报告不包含全量 records。
