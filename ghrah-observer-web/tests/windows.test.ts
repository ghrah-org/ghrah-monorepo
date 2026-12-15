import assert from "node:assert/strict";
import test from "node:test";
import { isReadonly, nextTick, shallowRef } from "vue";
import { en, zh } from "../src/desktop/locale.ts";
import { useWindows } from "../src/desktop/windows.ts";
import type { Application } from "../src/desktop/protocol.ts";

test("窗口只读，旧操作不能改变重新显示的窗口", async () => {
  const apps = shallowRef<Application[]>([]);
  const windows = useWindows(apps);
  windows.stage.value = { clientWidth: 960, clientHeight: 700, querySelector: () => null } as unknown as HTMLElement;
  const app = { entry: "first", id: "a", window: "w1" };
  apps.value = [app, { entry: "second", id: "b", window: "w2" }];
  await nextTick();
  assert.equal(windows.front.value, "w2");
  assert.ok(isReadonly(windows.lookup("w1")));
  windows.minimize("w2");
  assert.equal(windows.front.value, "w1");
  windows.raise("w2");
  assert.equal(windows.front.value, "w2");
  apps.value = [{ ...app, window: "new" }];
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
