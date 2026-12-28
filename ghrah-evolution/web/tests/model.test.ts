// 纯状态推导单测：列表归一化、视图回写、搜索筛选、轨迹分组与创建表单。
import test from "node:test";
import assert from "node:assert/strict";

import {
  abilityCatalogItems,
  applyViewToTasks,
  createTaskInput,
  describeStatus,
  filterTasks,
  filterTrajectories,
  groupTrajectories,
  isTerminalStatus,
  mergeTaskWithView,
  nextSelectedAfterTasks,
  normaliseSummary,
  reportBadge,
  resolveModelEndpoint,
  selectVisibleKeys,
  selectionSummary,
  taskIds,
  toggleSessionKey,
  trajectoryKey,
} from "../src/model.ts";
import { createTranslator } from "../src/messages.ts";
import type { CoreAbilityGroup } from "../src/types.ts";
import { sampleCatalog, sampleSummary, sampleView } from "./fixtures.ts";

const zh = createTranslator("zh-CN");

const sha = (digit: string) => `sha256:${digit.repeat(64)}`;
const manifestFiles = { "ability.yaml": sha("a") };

test("abilityCatalogItems 只收最新版本带完整包数据的组，优先 is_latest 并补全成员统计", () => {
  const groups: CoreAbilityGroup[] = [
    {
      full_name: "ghrah.core",
      title: "Core",
      versions: [
        {
          version: "0.3.0",
          origin: "builtin",
          is_latest: false,
          member_count: 1,
          package_root: "/abs/core/0.3.0",
          package_digest: sha("1"),
          files: manifestFiles,
        },
        {
          version: "0.4.0",
          origin: "builtin",
          is_latest: true,
          member_count: 2,
          package_root: "/abs/core/0.4.0",
          package_digest: sha("2"),
          files: manifestFiles,
        },
      ],
    },
    {
      full_name: "ghrah.fs",
      versions: [
        {
          version: "0.2.0",
          origin: "component",
          is_latest: true,
          member_count: 2,
          package_root: "D:/workspace/ability_packages/fs/0.2.0",
          package_digest: sha("3"),
          files: manifestFiles,
        },
      ],
    },
    {
      full_name: "ghrah.installed-skill",
      title: "Installed Skill",
      versions: [
        {
          version: "1.0.0",
          origin: "installed",
          is_latest: false,
          skills: ["old"],
          package_root: "/abs/installed-skill/1.0.0",
          package_digest: sha("4"),
          files: manifestFiles,
        },
        {
          version: "2.0.0",
          origin: "installed",
          is_latest: true,
          member_count: 3,
          skills: ["review"],
          operations: ["run"],
          package_root: "/abs/installed-skill/2.0.0",
          package_digest: sha("5"),
          files: { ...manifestFiles, "skills/review/SKILL.md": sha("6") },
        },
      ],
    },
    {
      full_name: "ghrah.overlay",
      title: null,
      versions: [
        {
          version: "1.2.0",
          origin: "installed",
          skills: ["a", "b"],
          operations: ["op"],
          package_root: "/abs/overlay/1.2.0",
          package_digest: sha("7"),
          files: manifestFiles,
        },
      ],
    },
    {
      full_name: "ghrah.partial",
      title: "Partial",
      versions: [
        {
          version: "1.0.0",
          origin: "installed",
          package_root: "/abs/partial/1.0.0",
          package_digest: sha("8"),
          files: manifestFiles,
        },
        {
          version: "1.1.0",
          origin: "installed",
          is_latest: true,
          package_root: "/abs/partial/1.1.0",
          package_digest: null,
          files: null,
        },
      ],
    },
    { full_name: "ghrah.empty", versions: [] },
  ];
  assert.deepEqual(abilityCatalogItems(groups), [
    {
      full_name: "ghrah.core",
      version: "0.4.0",
      title: "Core",
      member_count: 2,
      skill_count: 0,
      package_root: "/abs/core/0.4.0",
      package_digest: sha("2"),
      files: manifestFiles,
    },
    {
      full_name: "ghrah.fs",
      version: "0.2.0",
      title: undefined,
      member_count: 2,
      skill_count: 0,
      package_root: "D:/workspace/ability_packages/fs/0.2.0",
      package_digest: sha("3"),
      files: manifestFiles,
    },
    {
      full_name: "ghrah.installed-skill",
      version: "2.0.0",
      title: "Installed Skill",
      member_count: 3,
      skill_count: 1,
      package_root: "/abs/installed-skill/2.0.0",
      package_digest: sha("5"),
      files: { ...manifestFiles, "skills/review/SKILL.md": sha("6") },
    },
    {
      full_name: "ghrah.overlay",
      version: "1.2.0",
      title: undefined,
      member_count: 3,
      skill_count: 2,
      package_root: "/abs/overlay/1.2.0",
      package_digest: sha("7"),
      files: manifestFiles,
    },
  ]);
});

test("normaliseSummary 只保留原页回写的字段并标记 live", () => {
  const raw = sampleSummary({
    task_id: "evo-9",
    status: "failed",
    error_code: "E_FAIL",
    ability: { full_name: "ghrah/ability/x", version: "2.0.0", extra: true },
    decision: "reject",
    ignored: "drop",
  });
  const task = normaliseSummary(raw);
  assert.deepEqual(task, {
    task_id: "evo-9",
    status: "failed",
    error_code: "E_FAIL",
    ability: { full_name: "ghrah/ability/x", version: "2.0.0" },
    created_at: raw.created_at,
    started_at: raw.started_at,
    result_version: raw.result_version,
    decision: "reject",
    live: true,
  });
  assert.deepEqual(Object.keys(task).sort(), [
    "ability",
    "created_at",
    "decision",
    "error_code",
    "live",
    "result_version",
    "started_at",
    "status",
    "task_id",
  ]);
  // ability 缺失时两个子字段为 undefined。
  const bare = normaliseSummary(sampleSummary({ ability: undefined }));
  assert.deepEqual(bare.ability, { full_name: undefined, version: undefined });
});

test("mergeTaskWithView 用详情回写状态、能力、时间与 evaluation.decision", () => {
  const task = normaliseSummary(sampleSummary({ task_id: "evo-20261224-001", decision: "adopt", status: "running" }));
  const view = sampleView();
  view.task.status = "done";
  view.task.result_version = "1.1.0";
  view.context.ability = { full_name: "ghrah/ability/new", version: "1.1.0" };
  view.stages.evaluation.payload.decision = "manual_review";
  const merged = mergeTaskWithView(task, view as never);
  assert.equal(merged.task_id, task.task_id);
  assert.equal(merged.status, "done");
  assert.equal(merged.ability.full_name, "ghrah/ability/new");
  assert.equal(merged.ability.version, "1.1.0");
  assert.equal(merged.decision, "manual_review");
  assert.equal(merged.result_version, "1.1.0");
  assert.equal(merged.error_code, view.task.error_code);
  assert.equal(merged.live, true);
  // 没有 evaluation 阶段时 decision 回退 null。
  const noEval = sampleView();
  delete noEval.stages.evaluation;
  assert.equal(mergeTaskWithView(task, noEval as never).decision, null);
  // 无 evaluation payload 的 decision 也回退 null。
  const emptyEval = sampleView();
  emptyEval.stages.evaluation.payload = {};
  assert.equal(mergeTaskWithView(task, emptyEval as never).decision, null);
});

test("applyViewToTasks：命中则替换单条，未命中返回原数组", () => {
  const tasks = [
    normaliseSummary(sampleSummary({ task_id: "evo-a", status: "running" })),
    normaliseSummary(sampleSummary({ task_id: "evo-b", status: "queued" })),
  ];
  const view = sampleView();
  view.task.task_id = "evo-b";
  view.task.status = "done";
  view.context.ability = { full_name: "ghrah/ability/rollback", version: "2.0.0" };
  view.stages.evaluation.payload.decision = "adopt";

  const next = applyViewToTasks(tasks, view as never);
  assert.notEqual(next, tasks);
  assert.equal(next.length, 2);
  assert.equal(next[0], tasks[0]);
  assert.equal(next[1].status, "done");
  assert.equal(next[1].ability.full_name, "ghrah/ability/rollback");
  assert.equal(next[1].decision, "adopt");
  assert.equal(tasks[1].status, "queued", "原数组不被修改");

  const other = sampleView();
  other.task.task_id = "evo-missing";
  assert.equal(applyViewToTasks(tasks, other as never), tasks);
});

test("filterTasks 与 filterTrajectories 委托同一匹配规则", () => {
  const tasks = [
    normaliseSummary(sampleSummary({ task_id: "evo-a", status: "running", ability: { full_name: "ghrah/ability/rollback" } })),
    normaliseSummary(sampleSummary({ task_id: "evo-b", status: "done", ability: { full_name: "ghrah/ability/deploy-guard" } })),
    normaliseSummary(sampleSummary({ task_id: "evo-c", status: "rejected", ability: undefined })),
    normaliseSummary(sampleSummary({ task_id: "evo-d", status: "evaluating", ability: { full_name: "ghrah/ability/deploy-guard" } })),
  ];
  assert.deepEqual(taskIds(filterTasks(tasks, "all", "")), ["evo-a", "evo-b", "evo-c", "evo-d"]);
  assert.deepEqual(taskIds(filterTasks(tasks, "running", "")), ["evo-a", "evo-d"]);
  assert.deepEqual(taskIds(filterTasks(tasks, "done", "")), ["evo-b"]);
  assert.deepEqual(taskIds(filterTasks(tasks, "rejected", "")), ["evo-c"]);
  assert.deepEqual(taskIds(filterTasks(tasks, "all", "deploy")), ["evo-b", "evo-d"]);
  assert.deepEqual(taskIds(filterTasks(tasks, "running", "deploy")), ["evo-d"]);

  const catalog = sampleCatalog();
  assert.equal(filterTrajectories(catalog.trajectories, "").length, 3);
  assert.deepEqual(filterTrajectories(catalog.trajectories, "客户").map((item) => item.session_id), [
    "sess-001",
    "sess-002",
    "sess-003",
  ]);
  assert.deepEqual(filterTrajectories(catalog.trajectories, "retry").map((item) => item.session_id), ["sess-001"]);
  assert.deepEqual(filterTrajectories(catalog.trajectories, "缺乏").map((item) => item.session_id), []);
});

test("trajectoryKey 与 toggleSessionKey 不修改原集合", () => {
  const item = { project_id: "p1", session_id: "s1" };
  assert.equal(trajectoryKey(item), "p1\u0000s1");
  const first = new Set<string>();
  const second = toggleSessionKey(first, trajectoryKey(item));
  assert.equal(first.size, 0);
  assert.deepEqual([...second], ["p1\u0000s1"]);
  const third = toggleSessionKey(second, trajectoryKey(item));
  assert.deepEqual([...second], ["p1\u0000s1"]);
  assert.equal(third.size, 0);
  assert.notEqual(second, third);
});

test("selectVisibleKeys 用可见结果整体替换选择集", () => {
  const catalog = sampleCatalog();
  const keys = selectVisibleKeys(catalog.trajectories.slice(0, 2));
  assert.equal(keys.size, 2);
  assert.ok(keys.has(trajectoryKey(catalog.trajectories[0])));
  assert.ok(keys.has(trajectoryKey(catalog.trajectories[1])));
  assert.ok(!keys.has(trajectoryKey(catalog.trajectories[2])));
});

test("groupTrajectories：按 project 首次出现顺序，同名项目附加短 id", () => {
  const catalog = sampleCatalog();
  const groups = groupTrajectories(catalog.trajectories);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].projectId, "proj-alpha-11111111");
  assert.equal(groups[0].name, "客户");
  assert.equal(groups[0].label, "客户 · proj-alp");
  assert.deepEqual(groups[0].items.map((item) => item.session_id), ["sess-001", "sess-002"]);
  assert.equal(groups[1].projectId, "proj-beta-22222222");
  assert.equal(groups[1].label, "客户 · proj-bet");
  assert.deepEqual(groups[1].items.map((item) => item.session_id), ["sess-003"]);

  // 名称唯一时只显示名称；过滤后只剩一个同名项目时也不加后缀。
  const solo = groupTrajectories(catalog.trajectories.slice(0, 2));
  assert.equal(solo.length, 1);
  assert.equal(solo[0].label, "客户");

  // 无 project_id 时按 name 分组、无 name 时归为 unknown。
  const fallback = groupTrajectories([
    { session_id: "s1", project_id: "", project_name: "单项目" },
    { session_id: "s2", project_id: "", project_name: "" },
    { session_id: "s3", project_id: "p2", project_name: "" },
  ] as never);
  assert.deepEqual(fallback.map((group) => [group.projectId, group.name, group.label]), [
    ["单项目", "单项目", "单项目"],
    ["unknown", "unknown", "unknown"],
    ["p2", "p2", "p2"],
  ]);
});

test("selectionSummary：选择项顺序跟目录顺序、项目去重、能力与端点校验", () => {
  const catalog = sampleCatalog();
  const keys = new Set([
    trajectoryKey(catalog.trajectories[2]),
    trajectoryKey(catalog.trajectories[0]),
  ]);
  const summary = selectionSummary(catalog, keys, "ghrah/ability/deploy-guard", "glm-5.3", "unused");
  assert.deepEqual(summary.selectedItems.map((item) => item.session_id), ["sess-001", "sess-003"]);
  assert.equal(summary.selectedProjectCount, 2);
  assert.deepEqual(summary.selectedSelections, [
    { project_id: "proj-alpha-11111111", session_id: "sess-001" },
    { project_id: "proj-beta-22222222", session_id: "sess-003" },
  ]);
  assert.equal(summary.canCreate, true);
  assert.equal(summary.selectedAbilityName, "ghrah/ability/deploy-guard");
  assert.deepEqual(summary.selectedAbility, catalog.abilities[0]);
  assert.equal(summary.endpoint, "glm-5.3");

  const noAbility = selectionSummary(catalog, keys, null, "glm-5.3", "");
  assert.equal(noAbility.canCreate, false);
  assert.equal(noAbility.selectedAbilityName, null);
  assert.equal(noAbility.selectedAbility, null);

  const unknownAbility = selectionSummary(catalog, keys, "ghrah.ability-builder", "glm-5.3", "");
  assert.equal(unknownAbility.canCreate, false);
  assert.equal(unknownAbility.selectedAbilityName, null);
  assert.equal(unknownAbility.selectedAbility, null);

  const noSelection = selectionSummary(catalog, new Set(), "ghrah/ability/deploy-guard", "glm-5.3", "");
  assert.equal(noSelection.canCreate, false);
  assert.deepEqual(noSelection.selectedSelections, []);
  assert.equal(noSelection.selectedProjectCount, 0);

  const custom = selectionSummary(catalog, keys, "ghrah/ability/deploy-guard", "__custom", "  my/model  ");
  assert.equal(custom.endpoint, "my/model");
  const blankCustom = selectionSummary(catalog, keys, "ghrah/ability/deploy-guard", "__custom", "   ");
  assert.equal(blankCustom.endpoint, null);
  const emptyEndpoint = selectionSummary(catalog, keys, "ghrah/ability/deploy-guard", "", "");
  assert.equal(emptyEndpoint.endpoint, null);
});

test("resolveModelEndpoint：已有值保持，空值取首个模型或 glm-5.3", () => {
  const catalog = sampleCatalog();
  assert.equal(resolveModelEndpoint(catalog.models, "backup"), "backup");
  assert.equal(resolveModelEndpoint(catalog.models, ""), "glm-5.3");
  assert.equal(resolveModelEndpoint([], ""), "glm-5.3");
  assert.equal(resolveModelEndpoint([{ name: "first-model" }] as never, ""), "first-model");
});

test("createTaskInput：下发完整 ability 描述（仅五个线上字段）、trim taskId、透传模式与端点", () => {
  const ability = sampleCatalog().abilities[0];
  const selection = {
    selectedItems: [],
    selectedProjectCount: 1,
    selectedSelections: [{ project_id: "p1", session_id: "s1" }],
    canCreate: true,
    selectedAbility: ability,
    selectedAbilityName: ability.full_name,
    endpoint: "glm-5.3",
  };
  const expectedAbility = {
    full_name: ability.full_name,
    version: ability.version,
    package_root: ability.package_root,
    package_digest: ability.package_digest,
    files: ability.files,
  };
  assert.deepEqual(createTaskInput(selection, "  evo-x  ", "full"), {
    selections: [{ project_id: "p1", session_id: "s1" }],
    ability: expectedAbility,
    model_endpoint: "glm-5.3",
    task_id: "evo-x",
    mode: "full",
  });
  assert.deepEqual(Object.keys(createTaskInput(selection, "", "full").ability!).sort(), [
    "files",
    "full_name",
    "package_digest",
    "package_root",
    "version",
  ]);
  assert.deepEqual(createTaskInput({ ...selection, endpoint: null }, "", "ingest"), {
    selections: [{ project_id: "p1", session_id: "s1" }],
    ability: expectedAbility,
    model_endpoint: null,
    task_id: null,
    mode: "ingest",
  });
  assert.equal(createTaskInput({ ...selection, selectedAbility: null }, "", "full").ability, null);
});

test("nextSelectedAfterTasks：保留仍存在的选中项，否则回退首项", () => {
  const tasks = [
    normaliseSummary(sampleSummary({ task_id: "evo-a" })),
    normaliseSummary(sampleSummary({ task_id: "evo-b" })),
  ];
  assert.deepEqual(nextSelectedAfterTasks(tasks, "evo-b"), { selectedId: "evo-b", changed: false });
  assert.deepEqual(nextSelectedAfterTasks(tasks, "missing"), { selectedId: "evo-a", changed: true });
  assert.deepEqual(nextSelectedAfterTasks(tasks, null), { selectedId: "evo-a", changed: true });
  assert.deepEqual(nextSelectedAfterTasks([], "missing"), { selectedId: null, changed: true });
  assert.deepEqual(nextSelectedAfterTasks([], null), { selectedId: null, changed: true });
  assert.deepEqual(taskIds(tasks), ["evo-a", "evo-b"]);
});

test("isTerminalStatus 与 describeStatus/reportBadge", () => {
  for (const status of ["done", "failed", "rejected"]) assert.equal(isTerminalStatus(status), true, status);
  for (const status of ["created", "queued", "running", "evaluating"]) assert.equal(isTerminalStatus(status), false, status);
  assert.deepEqual(describeStatus("done", zh), { label: "已完成", color: "done" });
  assert.deepEqual(describeStatus("queued", zh), { label: "已排队", color: "running" });
  assert.equal(reportBadge("pass"), "done");
  assert.equal(reportBadge("fail"), "danger");
  assert.equal(reportBadge(undefined), "warn");
});
