import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import { encode } from "cborg";
import { decodeEnvelope, encodeFrame, envelope, MAX_FRAME, readFrames, referenceError } from "../src/wire.mjs";

function fixture(path) {
  return JSON.parse(readFileSync(new URL(path, import.meta.url)));
}

const mappingPath = "../../contracts/kernel/shared-mapping/v1/";
const mappingVectors = fixture(`${mappingPath}e1-vectors.json`);
const rpcPath = "../../contracts/kernel/rpc-payload/v1/";
const rpc = fixture(`${rpcPath}contract.json`);
const cases = fixture(`${rpcPath}cases.json`);
const vectors = {
  ...fixture("../../ghrah-kernel/tests/fixtures/mechanism-e1-interop.json"),
  ...mappingVectors, ...fixture(`${rpcPath}e1-vectors.json`),
};

test("普通调用保持内联，引用格式和预算与共同契约一致", () => {
  assert.equal(rpc.frame_bytes, MAX_FRAME);
  assert.deepEqual(rpc.mapped_directions, []);
  for (const [name, { direction, allowed, error }] of Object.entries(cases.references)) {
    const message = decodeEnvelope(Buffer.from(vectors[name].frame, "hex").subarray(4));
    assert.equal(referenceError(message, direction, allowed, rpc.selection.admission_generation), error);
    if (message.meta.rpc_payload_ref) assert.ok(referenceError(message, direction));
  }
  for (const { length, bytes } of cases.sizes) {
    assert.equal(encode(new Uint8Array(length)).length, bytes);
  }
  for (const { size, first, second, mapped, expected } of cases.choices) {
    const result = size <= Math.min(first, second) ? "inline" :
      mapped ? "reference" : size > first ? "MESSAGE_TOO_LARGE" : "check_next";
    assert.equal(result, expected);
  }
  for (const { caller, provider, action, directions } of cases.negotiation) {
    const offer = vectors[caller].envelope.meta.rpc_payload;
    const actor = vectors[provider]?.envelope.meta.rpc_payload;
    const selected = offer?.versions.includes(rpc.version) && actor?.versions.includes(rpc.version)
      ? offer.directions.filter(item => actor.actions.probe[action]?.includes(item)) : [];
    assert.deepEqual(selected, directions);
  }
});

test("大请求的提交与查询仅指向原调用，旧端不能领取", () => {
  const sample = fixture(`${rpcPath}requests.json`);
  const message = decodeEnvelope(encodeFrame(envelope("request", 1, sample.dispatch)).subarray(4));
  const ref = message.meta.rpc_payload_ref;
  assert.equal(referenceError(message, "request"), "NOT_SUPPORTED");
  assert.equal(referenceError(message, "request", true, "g1"), null);
  assert.equal(referenceError(message, "result", true, "g1"), "INVALID_ARGUMENT");
  assert.equal(ref.length, Buffer.byteLength(sample.body_utf8));
  assert.equal(ref.reference.split(":")[1], createHash("sha256").update(sample.body_utf8).digest("hex"));
  for (const entry of [sample.commit, sample.query]) {
    assert.equal(entry.invocation, message.meta.invocation_id);
    assert.equal(entry.reference, ref.reference);
  }
});

test("结果引用绑定同一版本，未协商的 Node 调用端拒绝领取", () => {
  const sample = fixture(`${rpcPath}results.json`);
  const message = decodeEnvelope(encodeFrame(envelope("response", 1, sample.wait)).subarray(4));
  const ref = message.meta.rpc_payload_ref;
  assert.equal(referenceError(message, "result"), "NOT_SUPPORTED");
  assert.equal(referenceError(message, "result", true, "g2"), "STALE_REFERENCE");
  assert.equal(referenceError(message, "request", true, "g1"), "INVALID_ARGUMENT");
  assert.equal(ref.length, Buffer.byteLength(sample.body_utf8));
  assert.equal(ref.reference, sample.claim.reference);
  assert.equal(ref.reference.split(":")[1], createHash("sha256").update(sample.body_utf8).digest("hex"));
});

test("共享映射的窗口、额度和结算向量与契约一致", () => {
  const contract = fixture(`${mappingPath}contract.json`);
  const selection = mappingVectors.reader_selection.envelope.meta.shared_mapping;
  assert.deepEqual(selection.modes, contract.modes);
  for (const [field, limit] of Object.entries(contract.defaults_linux)) {
    assert.equal(selection[field], limit);
  }
  assert.equal(mappingVectors.window_busy.envelope.error.code, contract.errors.previous_window_unsettled);
  assert.deepEqual(Object.keys(mappingVectors.window_settled.envelope.meta), contract.operations.query.response);
});

test("共享映射排空策略和接纳代切换与契约一致", () => {
  const contract = fixture(`${mappingPath}contract.json`);
  const draining = mappingVectors.policy_draining.envelope.meta;
  const expired = mappingVectors.policy_drain_expired.envelope.meta;
  const enabled = mappingVectors.policy_new_generation.envelope.meta;
  assert.deepEqual(Object.keys(draining), contract.operations.policy_status.response);
  assert.equal(expired.admission_generation, draining.admission_generation);
  assert.notEqual(enabled.admission_generation, expired.admission_generation);
  assert.equal(mappingVectors.drain_establishment_expired.envelope.error.code, contract.errors.drain_expired);
});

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
