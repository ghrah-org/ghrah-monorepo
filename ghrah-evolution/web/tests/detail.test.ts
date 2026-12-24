// 任务详情纯派生逻辑单测：汇总数、进度、阶段指标、标签页与原始数据选择器。
import test from "node:test";
import assert from "node:assert/strict";

import {
  DETAIL_STAGE_NAMES,
  aggregateMemberCount,
  buildTabs,
  computeTotals,
  evaluationHasDecision,
  metricFor,
  pickMember,
  rawOptionsFor,
  rawPayload,
  rawTextFor,
  stageClass,
  stageDoneCount,
  stageProgress,
  stageStatus,
} from "../src/detail.ts";
import { createTranslator } from "../src/messages.ts";
import { sampleView } from "./fixtures.ts";

const zh = createTranslator("zh-CN");

function payloads() {
  const view = sampleView();
  return {
    view,
    stages: view.stages,
    ingest: view.stages.ingest.payload,
    analysis: view.stages.analysis.payload,
    synthesis: view.stages.synthesis.payload,
    aggregate: view.stages.aggregate.payload,
    evaluation: view.stages.evaluation.payload,
    goalReport: view.stages.ingest.payload.goal_report,
    pool: view.context.pool,
  };
}

test("阶段顺序与原页一致", () => {
  assert.deepEqual(DETAIL_STAGE_NAMES, ["ingest", "analysis", "synthesis", "aggregate", "evaluation"]);
});

test("computeTotals：优先阶段 summary，标签按 pass/fail/unknown 计数", () => {
  const p = payloads();
  assert.deepEqual(computeTotals(p.ingest as never, p.goalReport as never, p.pool as never, p.analysis as never, p.synthesis as never), {
    trajectories: 12,
    included: 8,
    evolvable: 1,
    records: 3,
    rejected: 1,
    clusters: 2,
    patches: 2,
    pass: 1,
    fail: 1,
    unknown: 1,
  });
});

test("computeTotals：缺失 summary 时回退池计数、成员数组长度与空标签", () => {
  const p = payloads();
  const totals = computeTotals(
    { labels: {}, participation: { summary: { evolvable: 4 } } } as never,
    { included: 5 } as never,
    { count: 7 } as never,
    {} as never,
    {
      members: [
        { clusters: [{}, {}], applied: [{}] },
        { clusters: [{}], applied: [{}, {}] },
      ],
    } as never,
  );
  assert.deepEqual(totals, {
    trajectories: 7,
    included: 5,
    evolvable: 4,
    records: 0,
    rejected: 0,
    clusters: 3,
    patches: 3,
    pass: 0,
    fail: 0,
    unknown: 0,
  });
  // 全部为空时全部归零。
  assert.deepEqual(
    computeTotals({} as never, {} as never, {} as never, {} as never, { members: [] } as never),
    { trajectories: 0, included: 0, evolvable: 0, records: 0, rejected: 0, clusters: 0, patches: 0, pass: 0, fail: 0, unknown: 0 },
  );
});

test("stageProgress：按已落盘阶段记录数四舍五入，stageDoneCount 同步", () => {
  const p = payloads();
  assert.deepEqual(stageProgress(DETAIL_STAGE_NAMES, p.stages as never), { done: 5, total: 5, percent: 100 });
  assert.equal(stageDoneCount(DETAIL_STAGE_NAMES, p.stages as never), 5);

  const partial = { ingest: p.stages.ingest, analysis: p.stages.analysis } as never;
  assert.deepEqual(stageProgress(DETAIL_STAGE_NAMES, partial), { done: 2, total: 5, percent: 40 });
  assert.equal(stageDoneCount(DETAIL_STAGE_NAMES, partial), 2);

  assert.deepEqual(stageProgress(DETAIL_STAGE_NAMES, {} as never), { done: 0, total: 5, percent: 0 });
  assert.deepEqual(stageProgress([], {} as never), { done: 0, total: 0, percent: 0 });
});

test("stageStatus 与 stageClass：缺失 pending、failed 危险、running 活动、已落盘完成", () => {
  const p = payloads();
  assert.equal(stageStatus(p.stages as never, "ingest"), "done");
  assert.equal(stageStatus({} as never, "ingest"), "pending");
  assert.equal(stageClass(p.stages as never, "ingest"), "done");
  assert.equal(stageClass(p.stages as never, "synthesis"), "active");
  assert.equal(stageClass(p.stages as never, "evaluation"), "done");
  assert.equal(stageClass({} as never, "aggregate"), "");
  // 失败优先于存在记录；未知状态但已落盘的阶段仍显示 done。
  assert.equal(stageClass({ ingest: { status: "failed" } } as never, "ingest"), "danger");
  assert.equal(stageClass({ ingest: { status: "weird" } } as never, "ingest"), "done");
  assert.equal(stageClass({ ingest: { status: "running" } } as never, "ingest"), "active");
  // 状态字段为空时回退 pending，但记录存在仍算完成。
  assert.equal(stageClass({ ingest: {} } as never, "ingest"), "done");
});

test("metricFor：五阶段指标文本与语言切换", () => {
  const p = payloads();
  const totals = computeTotals(p.ingest as never, p.goalReport as never, p.pool as never, p.analysis as never, p.synthesis as never);
  assert.equal(metricFor("ingest", totals, "1.0.0", "1.1.0", "manual_review", zh), "12 条轨迹");
  assert.equal(metricFor("analysis", totals, "1.0.0", "1.1.0", "manual_review", zh), "3 条记录");
  assert.equal(metricFor("synthesis", totals, "1.0.0", "1.1.0", "manual_review", zh), "2 个补丁");
  assert.equal(metricFor("aggregate", totals, "1.0.0", "1.1.0", "manual_review", zh), "1.0.0 → 1.1.0");
  assert.equal(metricFor("aggregate", totals, "", "", null, zh), "— → —");
  assert.equal(metricFor("evaluation", totals, "1.0.0", "1.1.0", "manual_review", zh), "人工复核");
  assert.equal(metricFor("evaluation", totals, "1.0.0", "1.1.0", null, zh), zh("evolution.detail.decisions.pending"));
  // 未知决策值回退键路径（与原页 t 行为一致）。
  assert.equal(metricFor("evaluation", totals, "1.0.0", "1.1.0", "weird", zh), "evolution.detail.decisions.weird");
  assert.notEqual(metricFor("ingest", totals, "1.0.0", "1.1.0", null, createTranslator("en")), "12 条轨迹");
});

test("buildTabs：七个标签页、计数来源与 decision 决定 evaluation 计数", () => {
  const p = payloads();
  const totals = computeTotals(p.ingest as never, p.goalReport as never, p.pool as never, p.analysis as never, p.synthesis as never);
  const tabs = buildTabs(p.goalReport.records.length, totals, p.aggregate.members as never, p.evaluation.decision, zh);
  assert.deepEqual(tabs, [
    { id: "overview", label: "概览", count: null },
    { id: "ingest", label: "采集", count: 2 },
    { id: "analysis", label: "分析", count: 3 },
    { id: "synthesis", label: "合成", count: 2 },
    { id: "aggregate", label: "发布", count: 2 },
    { id: "evaluation", label: "评测", count: 1 },
    { id: "report", label: "报告", count: null },
  ]);
  const noDecision = buildTabs(0, totals, [], null, zh);
  assert.equal(noDecision.find((tab) => tab.id === "evaluation")?.count, null);
  assert.equal(noDecision.find((tab) => tab.id === "aggregate")?.count, 0);
});

test("pickMember：命中指定成员、缺失回退第一个、空列表为 null", () => {
  const p = payloads();
  const members = p.analysis.members;
  assert.equal(pickMember(members as never, "bob")?.member_key, "bob");
  assert.equal(pickMember(members as never, "alice")?.member_key, "alice");
  assert.equal(pickMember(members as never, "")?.member_key, "alice");
  assert.equal(pickMember(members as never, "nobody")?.member_key, "alice");
  assert.equal(pickMember([], "alice"), null);
  const synth = pickMember(p.synthesis.members as never, "bob");
  assert.equal(synth?.member_key, "bob");
  assert.equal(synth?.patch_changes, 1);
});

test("rawPayload / rawTextFor：full、context、report、单阶段与缺失阶段", () => {
  const p = payloads();
  assert.equal(rawPayload(p.view as never, "full"), p.view);
  assert.deepEqual(rawPayload(p.view as never, "context"), { context: p.view.context, context_meta: p.view.context_meta });
  assert.equal(rawPayload(p.view as never, "report"), p.view.report);
  for (const stage of DETAIL_STAGE_NAMES) {
    assert.equal(rawPayload(p.view as never, stage), p.view.stages[stage].payload);
  }
  assert.equal(rawPayload(p.view as never, "missing"), undefined);
  assert.equal(rawPayload(p.view as never, "toString"), undefined);

  assert.equal(rawTextFor(p.view as never, "full"), JSON.stringify(p.view, null, 2));
  assert.match(rawTextFor(p.view as never, "ingest"), /^\{\n  "goal_report": \{/);
  assert.equal(rawTextFor(p.view as never, "context"), JSON.stringify({ context: p.view.context, context_meta: p.view.context_meta }, null, 2));
  // 原始数据弹窗直接 JSON.stringify(undefined) 返回 undefined，不抛异常。
  assert.equal(rawTextFor(p.view as never, "missing"), undefined);
});

test("rawOptionsFor：完整视图、context、按 stage_order 展开、report", () => {
  const options = rawOptionsFor(DETAIL_STAGE_NAMES, zh);
  assert.deepEqual(options.map((option) => option.value), [
    "full",
    "context",
    "ingest",
    "analysis",
    "synthesis",
    "aggregate",
    "evaluation",
    "report",
  ]);
  assert.equal(options[0].label, "完整视图");
  assert.equal(options[1].label, "context");
  assert.equal(options.at(-1)?.label, "report");
});

test("aggregateMemberCount 与 evaluationHasDecision 的空值分支", () => {
  const p = payloads();
  assert.equal(aggregateMemberCount(p.aggregate as never), 2);
  assert.equal(aggregateMemberCount({} as never), 0);
  assert.equal(evaluationHasDecision(p.evaluation as never), true);
  assert.equal(evaluationHasDecision({} as never), false);
  assert.equal(evaluationHasDecision({ decision: null } as never), false);
});
