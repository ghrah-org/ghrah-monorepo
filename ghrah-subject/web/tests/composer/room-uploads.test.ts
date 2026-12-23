import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate } from "node:timers/promises";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { useRoomUploads } from "../../src/composer/room-uploads.ts";
import { readAttachment } from "../../src/room/attachment-data.ts";

const scope = {
  projectId: "a".repeat(32), roomId: "b".repeat(32), readOnly: false,
  seenRequestIds: new Set<string>(), refresh: async () => {},
};
const id = "c".repeat(32);
const retryId = "e".repeat(32);
const record = { attachment_id: id, filename: "说明.txt", mime: "application/octet-stream", size: 3 };
const block = { ...record, offset: 0, next_offset: null, data: "YWJj" };

function fixture(replies: unknown[]) {
  const calls: string[] = [];
  const host = {
    contentId: "test",
    async request(path: string, method: string, options: { body: unknown }) {
      assert.equal(method, "POST");
      if (path.endsWith("attachment-reserve")) {
        calls.push("reserve");
        assert.deepEqual(options.body, { project_id: scope.projectId, room_id: scope.roomId });
        return { upload_token: calls.filter(c => c === "reserve").length === 1 ? id : retryId };
      }
      calls.push("read");
      assert.equal(path, "/api/project-room/attachment-read");
      assert.deepEqual(options.body, { project_id: scope.projectId, room_id: scope.roomId, attachment_id: id, offset: 0 });
      const reply = replies.shift();
      if (reply instanceof Error) throw reply;
      return reply;
    },
    async upload(path: string) {
      calls.push("upload");
      if (calls.filter(c => c === "upload").length === 1) throw new Error("响应丢失");
      assert.equal(path, `/api/project-room/attachment-upload?upload_token=${retryId}`);
      return { ...record, attachment_id: retryId };
    },
  } as unknown as ObserverHost;
  const current = { ...scope };
  const uploads = useRoomUploads(host, current, "draft");
  uploads.add([new File(["abc"], record.filename)]);
  return { calls, uploads, current };
}

test("丢失完成回包后按原范围查证，只保存成品元数据", async () => {
  const { calls, uploads } = fixture([block]);
  await setImmediate();
  assert.deepEqual(calls, ["reserve", "upload", "read"]);
  assert.deepEqual(uploads.ready(), [record]);
  assert.equal(uploads.items.value[0]?.pending, undefined);
});

test("查证不可用或返回错号、损坏的块时，重试仍先查证，不重复上传", async () => {
  const { calls, uploads } = fixture([new Error("断开"), { ...block, attachment_id: "d".repeat(32) },
    { ...block, data: "YQ==" }, block]);
  await setImmediate();
  for (let n = 0; n < 3; n++) {
    const item = uploads.items.value[0]!;
    assert.equal(item.status, "failed");
    assert.deepEqual(uploads.ready(), []);
    await uploads.upload(item);
  }
  assert.deepEqual(uploads.ready(), [record]);
  assert.deepEqual(calls, ["reserve", "upload", "read", "read", "read", "read"]);
});

test("确认没有成品后等待显式重试，重试时仍查原编号", async () => {
  const missing = Object.assign(new Error("不存在"), { code: "NOT_FOUND" });
  const { calls, uploads, current } = fixture([missing, missing]);
  current.roomId = "f".repeat(32);
  await setImmediate();
  assert.deepEqual(calls, ["reserve", "upload", "read"]);
  await uploads.upload(uploads.items.value[0]!);
  assert.deepEqual(calls, ["reserve", "upload", "read", "read", "reserve", "upload"]);
  assert.deepEqual(uploads.ready(), [{ ...record, attachment_id: retryId }]);
});

test("读取按原字节偏移拼接，拒绝中途替换元数据", async () => {
  for (const valid of [true, false]) {
    const replies = [{ ...block, data: "YWI=", next_offset: 2 },
      { ...block, data: "Yw==", offset: 2, filename: valid ? record.filename : "替换.txt" }];
    const host = { request: async () => replies.shift() } as unknown as ObserverHost;
    const result = readAttachment(host, scope, id, new AbortController().signal);
    if (valid) assert.equal(await (await result).text(), "abc");
    else await assert.rejects(result, /不完整/);
  }
});
