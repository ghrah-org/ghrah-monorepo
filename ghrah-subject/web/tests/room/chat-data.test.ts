import assert from "node:assert/strict";
import test from "node:test";
import { deliveryLabel, isTurnControlTarget, isTurnData } from "../../src/room/turn-data.ts";
import { decodeSnapshot } from "../../src/room/chat-data.ts";

const turn = {
  turn_id: "turn-one", message_id: "msg-one", client_request_id: "client-one", text: "消息",
  state: "running", reply_id: null, reply: null, error: null,
};

test("保留未完成轮次和已提交回复", () => {
  const completed = { ...turn, state: "completed", reply_id: "reply-one", reply: "已回复" };
  const snapshot = { agent_name: "Agent", has_more: false, turns: [turn, completed] };
  assert.deepEqual(decodeSnapshot(snapshot), snapshot);
});

test("拒绝状态与回复矛盾的快照", () => {
  assert.throws(() => decodeSnapshot({
    agent_name: "Agent", has_more: false, turns: [{ ...turn, state: "completed" }],
  }), TypeError);
});

test("排队时按投递区分多条尚无轮次的消息", () => {
  const pending = { ...turn, turn_id: null, delivery_id: "d1", state: "queued" };
  const snapshot = { agent_name: "Agent", has_more: false,
    turns: [pending, { ...pending, delivery_id: "d2", message_id: "msg-two" }] };
  assert.deepEqual(decodeSnapshot(snapshot), snapshot);
  assert.throws(() => decodeSnapshot({ ...snapshot, turns: [{ ...pending, state: "running" }] }), TypeError);
});

test("分支历史区分待消费、触发和迭代补充，只有触发消息能控制轮次", () => {
  const pending = { ...turn, state: "pending", turn_id: null, sequence: "1", delivery_id: "d1",
    agent_id: "a", branch_id: "b", instance_id: null, generation: 0, pause_mode: null,
    submitted_at: null, started_at: null, finished_at: null };
  const trigger = { ...pending, turn_id: "t1", position: 0, iteration: 0, state: "processing" };
  const extra = { ...trigger, delivery_id: "d2", position: 1, iteration: 1 };
  assert.ok(isTurnData(pending));
  assert.ok(isTurnData(extra));
  assert.match(deliveryLabel(pending), /待消费/);
  assert.match(deliveryLabel(extra), /补充 · 第 2 次迭代/);
  assert.equal(isTurnControlTarget(pending), false);
  assert.equal(isTurnControlTarget(trigger), true);
  assert.equal(isTurnControlTarget(extra), false);
  assert.equal(isTurnData({ ...extra, iteration: -1 }), false);
});
