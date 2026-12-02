// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { onScopeDispose, readonly, ref, watch } from "vue";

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
  watch(active, setActive, { immediate: true });
  onScopeDispose(() => setActive(false));
  return readonly(now);
}
