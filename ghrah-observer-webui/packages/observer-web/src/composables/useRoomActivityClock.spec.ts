// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { mount } from "@vue/test-utils";
import { KeepAlive, h, nextTick, ref, type Ref } from "vue";
import { expect, it, vi } from "vitest";
import { useRoomActivityClock } from "./useRoomActivityClock";

it("freezes a hidden Room clock while a visible clock keeps ticking", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-02T08:00:00Z"));
  const current = ref(true);
  let roomClock!: Readonly<Ref<number>>;
  let sidebarClock!: Readonly<Ref<number>>;
  const room = {
    setup() {
      roomClock = useRoomActivityClock(() => true);
      return () => h("div", roomClock.value);
    },
  };
  const empty = { setup: () => () => h("div") };
  const wrapper = mount({
    setup() {
      sidebarClock = useRoomActivityClock(() => true);
      return () =>
        h("main", [
          h(KeepAlive, null, () => h(current.value ? room : empty)),
          h("div", sidebarClock.value),
        ]);
    },
  });
  try {
    await vi.advanceTimersByTimeAsync(1000);
    current.value = false;
    await nextTick();
    const pausedAt = roomClock.value;
    await vi.advanceTimersByTimeAsync(2500);
    expect(roomClock.value).toBe(pausedAt);
    expect(sidebarClock.value).toBe(pausedAt + 2000);
    current.value = true;
    await nextTick();
    expect(roomClock.value).toBe(pausedAt + 2500);
  } finally {
    wrapper.unmount();
    vi.useRealTimers();
  }
});
