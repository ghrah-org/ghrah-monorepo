import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { shallowRef } from "vue";
import { useLoans } from "../src/desktop/loans.ts";
import { decodeTopology, type Operation } from "../src/desktop/topology.ts";

const sample = JSON.parse(readFileSync(new URL("../../contracts/observer/desktop-loan.json", import.meta.url), "utf8"));
const decode = (patch: object) => decodeTopology(JSON.stringify({ ...sample, ...patch }));
const [loan] = sample.loans;
const [main, home, tabs, guest] = sample.slots;

test("双端共用接纳快照，外借内容只从原应用的所有权树枚举", () => {
  const snapshot = decode({})!;
  assert.deepEqual(snapshot.windows[1]!.guest, loan);
  assert.deepEqual(snapshot.apps[0]!.contents[0]!.loan, loan);
  assert.equal(snapshot.apps[1]!.contents.length, 1);
  assert.equal(snapshot.windows[0]!.tabs.length, 0);
  assert.ok(decode({ loans: [{ ...loan, origin: null }] }));
});

test("非法接纳、重复位置、失效的归还位置、未授权发布和未知协议均不投影", () => {
  for (const patch of [
    { schema: 2 }, { lenders: [] }, { lenders: ["@editor"] }, { editor: false }, { loans: [] },
    { loans: [loan, loan] }, { loans: [{ ...loan, binding: sample.desktop }] },
    { loans: [{ ...loan, surface: tabs.children[0] }] },
    { loans: [{ ...loan, origin: { parent: tabs.parent, slot: "tabs" } }] },
    { loans: [{ ...loan, destination: { parent: home.parent, slot: "guest" } }] },
    { slots: [main, home, tabs] }, { slots: [main, home, tabs, guest, guest] },
    { slots: [main, home, tabs, { ...guest, children: [] }] },
    { slots: [main, { ...home, children: guest.children }, tabs, guest] },
  ]) assert.equal(decode(patch), null);
});

test("重复借入同一内容后旧回调失效，接收端撤回或替换不会误写", () => {
  const restored = decode({ loans: [], slots: [main, { ...home, children: guest.children }, tabs] })!;
  const snapshot = shallowRef(restored);
  const writable = shallowRef(true);
  const sent: Operation[] = [];
  const links = useLoans({ snapshot, writable, send: op => sent.push(op) });
  const received: string[] = [];
  const target = { title: "Room", appendQuote(text: string) { received.push(text); return true; } };
  const withdraw = links.offer(loan.surface, target);
  const editorId = tabs.children[0];
  function borrow(binding: string) {
    const win = restored.windows[1]!;
    links.lend(restored.apps[0]!.contents[0]!, win, target);
    assert.equal(sent.at(-1)?.action, "lend");
    snapshot.value = decode({ loans: [{ ...loan, binding }], receipt: { request: sent.length, error: null } })!;
    return links.quote(snapshot.value.windows[1]!.guest!, editorId, () => editorId)!;
  }
  const old = borrow(loan.binding);
  assert.equal(old("首次"), true);
  snapshot.value = restored;
  assert.equal(old("已归还"), false);
  const fresh = borrow("a".repeat(32));
  assert.equal(old("上一轮选区"), false);
  writable.value = false;
  assert.equal(fresh("断线"), false);
  writable.value = true;
  assert.equal(fresh("当前选区"), true);
  withdraw();
  links.offer(loan.surface, target);
  assert.equal(fresh("同一对象再次登记"), false);
  links.offer(loan.surface, { ...target });
  assert.equal(fresh("已换接收端"), false);
  assert.deepEqual(received, ["首次", "当前选区"]);
});
