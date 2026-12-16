// Node 只读单动作 YAML，通过标准输入输出调用临时 Python Provider。
import assert from "node:assert/strict"
import { spawn } from "node:child_process"
import { once } from "node:events"
import { readFileSync } from "node:fs"
import { createInterface } from "node:readline"
import { test } from "node:test"
import Ajv2020 from "ajv/dist/2020.js"
import { parse } from "yaml"

function decode(text) {
  return JSON.parse(text, (_, value) => {
    if (Number.isInteger(value) && !Number.isSafeInteger(value)) {
      throw new RangeError("整数超出 JavaScript 安全范围")
    }
    return value
  })
}

function client(action, send) {
  const file = new URL(`../protocol/core-abilities/agent/${action}.yaml`, import.meta.url)
  const doc = parse(readFileSync(file, "utf8"))
  assert.equal(doc.action, action)
  assert.equal(doc.contract, "ghrah.core.agent/v1")
  const ajv = new Ajv2020({ strict: true })
  const input = ajv.compile(doc.input)
  const output = ajv.compile(doc.output)

  async function read(body) {
    const chunks = []
    for (;;) {
      assert.ok(input(body), ajv.errorsText(input.errors))
      const { value, error } = await send(doc.action, body)
      assert.equal(error, undefined)
      assert.ok(output(value), ajv.errorsText(output.errors))
      if (body.through != null) assert.equal(value.through, body.through)
      if (!("json_fragment" in value)) {
        assert.equal(chunks.length, 0)
        return value
      }
      assert.equal(value.offset, body.offset ?? 0)
      chunks.push(value.json_fragment)
      if (value.next_offset === null) {
        const full = decode(chunks.join(""))
        assert.ok(output(full), ajv.errorsText(output.errors))
        assert.equal(full.through, value.through)
        assert.ok(!("json_fragment" in full))
        return full
      }
      assert.equal(value.next_offset, value.offset + value.json_fragment.length)
      body = { ...body, through: value.through, offset: value.next_offset }
    }
  }
  return { doc, input, read }
}

test("从四份 YAML 独立构造查询，重组分片后继续翻页", { timeout: 30000 }, async () => {
  const child = spawn("uv", [
    "run", "--offline", "--no-sync", "python", "-B", "ghrah-core/tests/history_protocol_case.py",
  ], { cwd: new URL("../../", import.meta.url), stdio: ["pipe", "pipe", "inherit"] })
  const exit = once(child, "exit")
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]()
  async function receive() {
    const line = await lines.next()
    assert.ok(!line.done, "临时 Provider 意外停止")
    return decode(line.value)
  }
  const fragments = new Set()
  async function send(action, body, caller = "owner") {
    child.stdin.write(JSON.stringify({ action, body, caller }) + "\n")
    const reply = await receive()
    if (reply.value?.json_fragment) fragments.add(action)
    return reply
  }
  try {
    const agents = await receive()
    for (const ids of agents) {
      for (const kind of ["events", "state", "turn", "iteration"]) {
        const action = "agent_history_" + kind
        const { doc, input, read } = client(action, send)
        const query = { ...doc.example }
        for (const key of Object.keys(query)) {
          if (Object.hasOwn(ids, key)) query[key] = ids[key]
        }
        assert.ok(input(query))
        assert.ok(!input({ ...query, through: false }))
        assert.ok(!input({ ...query, principal: "other" }))
        assert.ok(!input({ ...query, offset: 16000 }))
        const denied = await send(action, query, "other")
        assert.equal(denied.error, "AGENT_NOT_FOUND")
        assert.ok(doc.errors[denied.error])
        const invalid = await send(action, { ...query, offset: 16000 })
        assert.equal(invalid.error, "INVALID_ARGUMENT")
        assert.ok(doc.errors[invalid.error])
        if (kind !== "events") {
          const invisible = await send(action, { ...query, through: 0 })
          assert.equal(invisible.error, "BRANCH_NOT_FOUND")
          assert.ok(doc.errors[invisible.error])
        }
        if (kind === "events") query.limit = 100
        const result = await read(query)
        assert.equal(result.agent_id, ids.agent_id)
        if (kind === "events" && result.next_after !== null) {
          const last = await read({ ...query, through: result.through, after: result.next_after })
          assert.equal(last.next_after, null)
          assert.equal(last.through, result.through)
          assert.ok(last.events[0].position > result.next_after)
          assert.equal(last.events.at(-1).position, result.through)
        }
        if (kind === "state") assert.equal(result.attachments, "references_only")
        if (kind === "turn") assert.equal(result.state, "completed")
        if (kind === "iteration") assert.equal(result.inputs.at(-1).text, "开始")
      }
    }
    assert.deepEqual(fragments, new Set([
      "agent_history_events", "agent_history_state", "agent_history_iteration",
    ]))
  } finally {
    child.stdin.end()
    const [code] = await exit
    assert.equal(code, 0)
  }
})

test("拒绝解析会被静默舍入的历史位置", () => {
  assert.throws(() => decode('{"through":9007199254740993}'), RangeError)
})
