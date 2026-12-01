import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { encode } from "cborg";
import { decodeEnvelope, encodeFrame, envelope, MAX_FRAME, readFrames } from "../src/wire.mjs";

const vectors = JSON.parse(readFileSync(new URL(
  "../../ghrah-kernel/tests/fixtures/mechanism-e1-interop.json", import.meta.url,
)));

async function collect(chunks) {
  const frames = [];
  for await (const frame of readFrames(chunks)) frames.push(frame);
  return frames;
}

function fields(message) {
  const payload = message.opaque_payload;
  return { ...message, opaque_payload: payload === null ? null : Buffer.from(payload).toString("hex") };
}

test("共用信封可跨任意帧边界切分并合并读入", async () => {
  const cases = Object.values(vectors);
  const combined = Buffer.concat(cases.map(({ frame }) => Buffer.from(frame, "hex")));
  const chunks = [combined.subarray(0, 2), combined.subarray(2, 12), combined.subarray(12)];
  const frames = await collect(chunks);
  assert.equal(frames.length, cases.length);
  for (const [index, frame] of frames.entries()) {
    const message = decodeEnvelope(frame);
    const expected = cases[index].envelope;
    assert.deepEqual(fields(message), expected);
    const [encoded] = await collect([encodeFrame(message)]);
    assert.deepEqual(fields(decodeEnvelope(encoded)), expected);
  }
});

test("帧长度边界与 EOF", async () => {
  const header = Buffer.alloc(4);
  header.writeUInt32BE(MAX_FRAME);
  const body = Buffer.alloc(MAX_FRAME, 42);
  assert.deepEqual(await collect([header, body.subarray(0, 1024), body.subarray(1024)]), [body]);
  await assert.rejects(collect([header, body.subarray(0, MAX_FRAME - 1)]), /截断/);
  await assert.rejects(collect([header.subarray(0, 3)]), /截断/);
  assert.deepEqual(await collect([]), []);
  header.writeUInt32BE(MAX_FRAME + 1);
  await assert.rejects(collect([header]), /长度/);
  await assert.rejects(collect([Buffer.alloc(4)]), /长度/);
  assert.throws(() => encodeFrame(envelope("request", 1, {}, body)), /64 KiB/);
});

test("控制信封将载荷视为字节串并校验 profile 和错误对象", () => {
  assert.throws(() => decodeEnvelope(encode({ ...envelope("request", 1), profile: "e0" })), /信封/);
  assert.throws(() => decodeEnvelope(encode(envelope("request", 1, {}, "string"))), /信封/);
  assert.throws(() => decodeEnvelope(encode(envelope("response", 1, {}, null, "error"))), /错误/);
  assert.throws(() => decodeEnvelope(Buffer.from([0xff])), /解码/);
});
