import assert from "node:assert/strict";
import test from "node:test";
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
