import assert from "node:assert/strict";
import test from "node:test";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { readTurnDetail } from "../../src/room/room-turn-detail.ts";
import type { TurnData } from "../../src/room/turn-data.ts";

const room = { projectId: "project", roomId: "room" };
const turn: TurnData = {
  delivery_id: "delivery", agent_id: "agent", room_id: room.roomId, turn_id: "turn", branch_id: "branch",
  sequence: "1", message_id: "message", generation: 1, instance_id: null, state: "completed",
  text: "新的内容", reply: null, pause_mode: null, error: null, submitted_at: null, started_at: null,
  finished_at: null, client_request_id: null,
};
const signal = new AbortController().signal;
const stale = Object.assign(new Error("已过期"), { code: "STALE_REFERENCE" });

test("详情版本过期后从零重读，不拼接旧块或跨版本解码半个汉字", async () => {
  const bytes = Buffer.from(JSON.stringify(turn));
  const split = bytes.indexOf("新") + 1;
  const calls: unknown[] = [];
  const host = {
    async request(_path: string, _method: string, { body }: { body: { detail: unknown } }) {
      calls.push(body.detail);
      if (calls.length === 2) throw stale;
      const offset = calls.length === 4 ? split : 0;
      const part = calls.length === 1 ? Buffer.from([0xe6]) : bytes.subarray(offset, offset ? undefined : split);
      return { data: part.toString("base64"), version: calls.length === 1 ? "old" : "new", offset,
        next_offset: offset ? null : part.length };
    },
  } as unknown as ObserverHost;
  assert.deepEqual(await readTurnDetail(host, room, turn, signal), turn);
  const first = { agent_id: "agent", delivery_id: "delivery", version: null, offset: 0 };
  assert.deepEqual(calls, [first, { ...first, version: "old", offset: 1 }, first,
    { ...first, version: "new", offset: split }]);
});

test("拒绝错室和错轮次，连续失效只自动重读一次", async () => {
  for (const changes of [{ room_id: "other" }, { turn_id: "other" }, { message_id: "other" },
    { delivery_id: "other" }, { branch_id: "other" }, { generation: 2 }, { instance_id: "stale" },
    { client_request_id: "other" }, { sequence: "2" }]) {
    const data = Buffer.from(JSON.stringify({ ...turn, ...changes })).toString("base64");
    const host = { request: async () => ({ version: "v", offset: 0, next_offset: null, data }) } as unknown as ObserverHost;
    await assert.rejects(readTurnDetail(host, room, turn, signal), /不符/);
  }
  let count = 0;
  const host = { request: async () => { count++; throw stale; } } as unknown as ObserverHost;
  await assert.rejects(readTurnDetail(host, room, turn, signal), /已过期/);
  assert.equal(count, 2);
});

test("即使通信层在切室取消后仍返回最后一块，也不交付旧详情", async () => {
  const controller = new AbortController();
  const data = Buffer.from(JSON.stringify(turn)).toString("base64");
  const host = { request: async () => {
    controller.abort();
    return { version: "v", offset: 0, next_offset: null, data };
  } } as unknown as ObserverHost;
  await assert.rejects(readTurnDetail(host, room, turn, controller.signal), { name: "AbortError" });
});
