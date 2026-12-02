// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { computed, onActivated, onDeactivated, onScopeDispose, ref, watch } from "vue";

const now = ref(Date.now());
const activeViews = new Set<symbol>();
let timer: ReturnType<typeof setInterval> | undefined;

export function useRoomActivityClock(active: () => boolean) {
  const view = Symbol();
  function setActive(enabled: boolean) {
    if (enabled) activeViews.add(view);
    else activeViews.delete(view);
    if (activeViews.size && timer === undefined) {
      now.value = Date.now();
      timer = setInterval(() => {
        now.value = Date.now();
      }, 1000);
    } else if (!activeViews.size && timer !== undefined) {
      clearInterval(timer);
      timer = undefined;
    }
  }
  const visible = ref(true);
  const pausedAt = ref(now.value);
  watch(active, (enabled) => setActive(visible.value && enabled), { immediate: true });
  onActivated(() => {
    visible.value = true;
    if (active()) {
      now.value = Date.now();
      setActive(true);
    }
  });
  onDeactivated(() => {
    pausedAt.value = now.value;
    visible.value = false;
    setActive(false);
  });
  onScopeDispose(() => setActive(false));
  return computed(() => (visible.value ? now.value : pausedAt.value));
}
