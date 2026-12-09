# feat(core,subject,webui): Skill 质量检查与成员级自进化

## Summary

本分支按「Core 提供能力 → Subject 提供管理面 → Web 提供页面 → Protocol 作为唯一 wire 契约」落地两块功能：

- **Skill 质量检查**：对能力包做一次 agentic 体检（静态取读 + 模型逐项判定），产出可准入的报告；任务支持创建、启动、结束、重试，并按 Project 归属与过滤。
- **成员级自进化**：把真实会话轨迹归一化后转成 ability 成员的补丁候选，经候选聚合、T1 完整性校验、评测与自动采纳，落成新的 ability 版本；任务由 Worker 扫描领取，进程崩溃后可恢复。

分支还补齐了后半段的生产可用性：跨 project 轨迹聚合、创建与启动分离、失败重试、任务结束报告、终态写回、自动落版本、阶段日志，以及本地前端跨域修复。

另外在仓库外做了独立算法验证项目 `D:\codeWorkSpace\evolution-standalone`：把 Evolution 核心算法复制成 `evolution_algo`，ability 摘要/版本/安装也由本地 `ability_package.py` 重写，模型客户端只读环境变量，项目自带 `pyproject.toml`/`uv.lock`/`.venv`，不 import 任何 `ghrah` 或 agentconf 模块。该目录不属于本 PR diff，只作为可重复的本地实验/调试入口。

### 落位

```text
ghrah-core/src/ghrah/
├── quality/                 # 检查任务：取证 → 模型判定 → 归一化自检 → 结论
└── core/
    ├── api/                 # 新增 quality 能力 + sessions.trajectories
    └── read/                # 轨迹目录聚合

ghrah-protocol/src/ghrah/protocol/
├── quality_control.py       # 质量检查 wire 契约
└── config_types.py

ghrah-subject/src/ghrah/subject/
├── quality/                 # /api/v1/quality + 能力包定位 + worker
└── evolution/               # /api/v1/evolution + worker + 目录 + 核心流水线
    ├── core/ingest/         # P0 目标、label 判定、参与分析
    ├── core/members/        # P2/P3 成员分析
    ├── core/patches/        # P10 补丁合成
    ├── core/release/        # 候选聚合 / T1 校验 / 评测 / 采纳
    └── core/tasks/          # 任务快照、队列、流水线、结束报告

ghrah-observer-webui/packages/observer-web/src/
├── pages/evolution.vue
├── components/quality/      # 列表 / 创建弹窗 / 报告 / 阶段步进器
└── composables/useQualityCheck.ts
```

### 自进化任务生命周期

```text
POST /api/v1/evolution/tasks
  → 冻结 selections / pool / source / label snapshot
  → tasks + task_context（全局 evolution.db，status=created）
  → 不执行

POST /api/v1/evolution/tasks/{id}/start
  → created → queued
  → queued → ingesting（条件 UPDATE）
  → execute_claim → _run_sync

Worker
  → 只扫描 queued 任务
  → claim_next → claim_task → execute_claim
  → 崩溃遗留的中间状态任务恢复为 queued
```

运行流水线：

```text
run_task_end_to_end
  ├─ run_task
  │    ├─ 按 source_db 分组重建轨迹
  │    ├─ P0 逐轨迹判定
  │    ├─ derive_labels（规则 label + unknown 模型兜底）
  │    ├─ participation / eval split
  │    └─ 创建成员子任务
  ├─ analysis（P2/P3，按参与轨迹）
  ├─ synthesis
  │    ├─ P8 跨轨迹机制聚类
  │    ├─ 每个 cluster 调 P10
  │    └─ P11 合并提案，只在内存应用补丁
  ├─ aggregate（临时完整包 + 摘要）
  ├─ verify_candidate（T1 完整性）
  ├─ evaluation
  ├─ adopt（验证通过后直接安装临时包）
  └─ report（从 tasks/context/task_state 生成，不落盘）
```

终态：

```text
done      验证通过并采纳，或评测结束待人工复核
rejected  无补丁 / 轨迹被拒绝
failed    执行异常
cancelled 用户取消（rejected + error_code=cancelled）
```

### 跨 project 选择

一条任务可以聚合多个 project 的轨迹：

```json
{
  "selections": [
    {"project_id": "p1", "session_id": "s1"},
    {"project_id": "p2", "session_id": "s2"}
  ]
}
```

- 选择键为 `(project_id, session_id)`，避免同名 session 冲突。
- `task_context` 同时记录 `sources`、`selections` 与带 `project_id/source_db` 的 pool refs。
- 旧任务仍兼容单 `source`；旧客户端仍可发送 `session_ids`。
- ability 版本未在 action-chain 中存储，当前统一使用用户选择的 ability 版本，后续再精细化。

### 结束报告

任务结束不再写 `report.json`；`GET /tasks/{id}` 由 `build_report_from_states` 从
`tasks` + `task_context` + `task_state` 现场生成同结构报告：

```json
{
  "status": "done",
  "decision": "adopt",
  "problems": [
    {"member_key": "cutting-tool-cam", "kind": "failure_causes", "title": "缺少参数校验"}
  ],
  "changes": [
    {"member_key": "cutting-tool-cam", "files": 15, "applied": 2}
  ],
  "verification": {"ok": true, "checks": [], "violations": []},
  "version": {
    "base_version": "0.6.6",
    "candidate_version": "0.6.7",
    "adopted": true,
    "installed_version": "0.6.7"
  },
  "notices": []
}
```

Web overview 直接展示「识别到的问题 / 修改点 / 验证修改 / Ability 版本」。

### 失败重试

```text
POST /api/v1/evolution/tasks/{id}/retry
  → 仅 failed
  → reset_failed_task + delete_states（清空阶段状态）
  → 保留 task_context / evolution.db / label_snapshot
  → status=created → /start
```

### 关键决定

| 决定 | 理由 |
|---|---|
| 创建 ≠ 执行 | 页面可先创建，用户显式启动后才消耗模型 |
| 一个任务聚合多个 project | 自迭代只关心轨迹证据，来源 project 仅作审计 |
| 结束自动落版本 | 验证通过后直接安装 candidate，减少人工步骤 |
| 报告从数据库状态生成 | 问题、修改、验证、版本同源可审计，且不额外落盘 |
| 失败任务原地重试 | 保留 task_id 与快照，清理旧阶段产物后重跑 |
| Worker 只领取 queued | 避免创建即执行，支持显式启动与崩溃恢复 |
| 零补丁不聚合 | 成员 `changed_files` 为空时不进入候选，避免自动安装 no-op 版本 |
| 端口显式继承 | 包内实现使用 `ABC + @abstractmethod`，读者可直接看到端口与实现关系；跨包/第三方适配仍可按需使用 Protocol |

## Evidence

### 测试与门禁

| 项 | 命令 | 结果 |
|---|---|---|
| Python Evolution/Subject 全量 | `uv run pytest ghrah-subject -q` | **1054 passed, 23 skipped**；另有 1 个本机 `connection_refused` 文案断言失败，与 Evolution 无关 |
| Evolution 前端 | `pnpm --filter @ghrah/observer-web exec vitest run src/pages/evolution.spec.ts` | **9 passed** |
| Web 类型 | `pnpm --filter @ghrah/observer-web type-check` | exit 0 |
| Web lint | `pnpm --filter @ghrah/observer-web lint` | exit 0（仅既有 warning） |
| Web build | `pnpm --filter @ghrah/observer-web build` | 成功 |
| Python lint/format | `uv run ruff check … && uv run ruff format --check …` | 通过 |

### 真实端到端

**跨 project 目录**（debug_v3 导入数据）：

```text
43 条轨迹 / 25 个项目
```

**创建任务**（9 个 selection，跨 8 个项目）：

```text
POST /api/v1/evolution/tasks → 201
task_id = evo-20261203111724-935c90
status  = created
ability = cutting_tool.cutter-agent 0.4.1
```

**CORS 预检**：

```text
OPTIONS /api/v1/evolution/tasks
Origin: http://127.0.0.1:5173
→ 200
access-control-allow-origin: http://127.0.0.1:5173
```

### 独立算法验证

仓库外项目 `D:\codeWorkSpace\evolution-standalone` 复用现有 debug_v3 数据，不依赖 Subject 服务：

```text
metadata.json: 9 条 selection / 8 个 project
ability: cutting_tool.cutter-agent 0.4.1
model: deepseek-v4.1-flash（P0 9 次 + P10 4 次调用，HTTP 200）
result: status=done, decision=adopt, version=0.4.1 → 0.4.2
```

这次 P10 在 `cutting-tool-requirement` 产生 1 个 replace 补丁，T1 校验通过并自动安装 0.4.2。独立运行同时发现并修复了一个真实问题：零补丁成员原本会被 `patch/files` 的基础文件快照误判为修改，聚合出一个 no-op 候选并自动安装；现在 `aggregate_task` 会读取 `patch_changes`，零补丁成员不进入候选。

**自动落版本**（core 测试，Static judge）：

```text
baseline 1.0.0 → candidate 1.0.1
verification ok
adoption.version = 1.0.1
report.version.installed_version = 1.0.1
```

### Before / After

- **Before**：
  - 创建任务后没有可靠的终态写回，`ingest` 任务会残留 `running`，`manual_review` 任务会残留 `evaluating`。
  - 创建即被 Worker 自动领取，无法先创建再启动。
  - 失败任务不能重试。
  - 任务结束后只有产物文件，没有统一报告；没有自动安装新版本。
  - 跨 project 创建受限；5173 前端访问 4212 时 POST 预检被 CORS 拒绝。
- **After**：
  - 创建/启动/重试状态完整写回；ingest、manual_review、no_patch、exception 都有明确终态。
  - 零补丁成员不再被聚合为候选，避免自动安装没有实际修改的 no-op 版本。
  - full 模式验证通过自动采纳并安装新 ability 版本。
  - 报告由数据库状态生成，overview 报告卡片展示问题、修改、验证、版本。
  - 跨 project 创建、失败重试、阶段日志、5173↔4212 CORS 均可用。

## Merge Danger

**Door:** two-way

代码可整体 revert；新增能力、路由、页面均为增量。数据侧会留下 `quality.db` 与全局 `evolution.db`，revert 不删除，但位于实例数据目录，不影响 Core 权威库。**注意**：自动落版本会实际写入实例 ability 根目录；若不希望自动安装，需先关闭自动采纳或 revert 后手动回退版本。

**Blast Radius:** broad

- **协议面**：新增 quality 检查 wire 视图与轨迹目录视图；TS 契约需双侧同步，改动协议需重新导出。
- **Core 装配**：新增 quality 能力与 `sessions.trajectories` 读面；接口与 handler/catalog 同步，漏注册会 fail-fast。
- **Subject 启动路径**：quality/evolution 两个 router 与后台 worker 挂在 Observer FastAPI app 的 lifespan 上；多实例部署需显式设置外部 Worker。
- **数据根默认值**：Evolution 默认 `~/.ghrah/evolution`，多实例需显式设 `GHRAH_EVOLUTION_ROOT`；debug_v3 联调使用独立数据根。
- **UI 可见性**：Evolution 工作区页签与任务报告卡片；报告由 `task_state` 现场生成。
- **运行行为**：full 任务验证通过会自动采纳并安装候选版本，这是本 PR 最大的行为变化；零补丁已被聚合守卫拦截，但真实补丁仍会写入实例 ability 根目录。
- **独立验证入口**：`D:\codeWorkSpace\evolution-standalone` 是仓库外本地项目，自带独立依赖和 venv，不参与本仓构建、测试和部署；仅用于算法调试，不能当作生产发布物。
- **部署生效**：已安装实例需执行 `ghrah update` / `ghrah dev run` 重新构建；仅 `ghrah restart` 仍会运行旧 generation。debug_v3 的 `distro.ref` 应指向新分支。
