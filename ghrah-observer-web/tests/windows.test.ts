import assert from "node:assert/strict";
import test from "node:test";
import { isReadonly, nextTick, shallowRef } from "vue";
import { en, zh } from "../src/desktop/locale.ts";
import { useWindows, type WindowRef } from "../src/desktop/windows.ts";

test("窗口只读，旧操作不能改变重新显示的窗口", async () => {
  const refs = shallowRef<WindowRef[]>([]);
  const windows = useWindows(refs);
  windows.stage.value = { clientWidth: 960, clientHeight: 700, querySelector: () => null } as unknown as HTMLElement;
  const first = { entry: "app", id: "w1" };
  refs.value = [first, { ...first, id: "w2" }];
  await nextTick();
  assert.equal(windows.front.value, "w2");
  assert.ok(isReadonly(windows.lookup("w1")));
  windows.minimize("w2");
  assert.equal(windows.front.value, "w1");
  windows.raise("w2");
  assert.equal(windows.front.value, "w2");
  refs.value = [{ ...first, id: "new" }];
  await nextTick();
  windows.maximize("w1");
  windows.minimize("w1");
  assert.equal(windows.lookup("w1"), undefined);
  assert.equal(windows.lookup("new")?.maximized, false);
  assert.equal(windows.front.value, "new");
});

test("桌面中英文资源使用相同文案键", () => {
  assert.deepEqual(Object.keys(en).sort(), Object.keys(zh).sort());
});
