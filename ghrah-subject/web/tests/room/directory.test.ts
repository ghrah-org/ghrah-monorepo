import assert from "node:assert/strict";
import test from "node:test";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { managementApi, room } from "../../src/api.ts";

const project_id = "a".repeat(32);
const room_id = "b".repeat(32);
const agent_id = "c".repeat(32);
const item = { project_id, room_id, name: "甲室", revision: 0, archived: false };
const summary = { count: 1, preview: [{ agent_id, name: "作者" }] };

test("目录按需省略摘要，空室保留零人数和空预览", () => {
  assert.deepEqual(room(item), item);
  const empty = { ...item, member_summary: { count: 0, preview: [] } };
  assert.deepEqual(room(empty), empty);
  for (const patch of [
    { member_summary: null }, { archived: 0 }, { revision: false },
    { member_summary: { count: 0, preview: null } },
  ]) assert.throws(() => room({ ...item, ...patch }), TypeError);
});

test("目录和详情显式请求摘要，成员页保留归档标志和空的末页游标", async () => {
  const signal = new AbortController().signal;
  const detail = { ...item, member_summary: summary };
  const member = { agent_id, name: "作者", archived: true };
  const api = managementApi({
    async request(path, method, options) {
      assert.equal(method, "POST");
      assert.equal(options?.signal, signal);
      if (path === "/api/subject/project/room-list") {
        assert.deepEqual(options?.body, {
          project_id, cursor: null, include_archived: true, include_member_summary: true,
        });
        return { items: [detail], next_cursor: room_id };
      }
      if (path === "/api/subject/project/room-get") {
        assert.deepEqual(options?.body, { project_id, room_id, include_member_summary: true });
        return detail;
      }
      assert.equal(path, "/api/subject/project/room-member-list");
      assert.deepEqual(options?.body, { project_id, room_id, cursor: null });
      return {
        items: [{ ...member, active: true, default_branch_id: "d".repeat(32) }],
        next_cursor: null,
      };
    },
  } as ObserverHost);
  const page = await api.rooms(project_id, null, signal);
  assert.equal(page.next, room_id);
  assert.deepEqual(page.items, [await api.room(project_id, room_id, signal)]);
  const result = await api.roomMembers(project_id, room_id, null, signal);
  assert.deepEqual(result.items, [member]);
  assert.equal(result.next, null);
});
