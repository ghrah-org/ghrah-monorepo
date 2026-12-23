import { shallowRef } from "vue";
import type { ObserverConnection, ObserverConnectionState } from "./host-contract.ts";

export function connection(url: string, connect: () => void, disconnect: () => void) {
  const status = shallowRef<ObserverConnectionState>("connecting");
  type Listener = (value: ObserverConnectionState) => void;
  const listeners = new Set<Listener>();
  const pending: ObserverConnectionState[] = [];
  let notifying = false;

  function notify(listener: Listener, value: ObserverConnectionState, initial = false) {
    function failed() {
      if (initial) listeners.delete(listener);
      console.error("构件连接状态通知失败", value);
    }
    try {
      // 类型为 void 的订阅者也可以是异步函数。通知不能等待构件完成。
      Promise.resolve(listener(value)).catch(failed);
    } catch {
      failed();
    }
  }

  function report(value: ObserverConnectionState) {
    if ((pending.at(-1) ?? status.value) === value) return;
    pending.push(value);
    if (notifying) return;
    notifying = true;
    try {
      // 回调可以断开连接。先交付本轮状态，再处理回调触发的后续状态。
      for (const next of pending) {
        status.value = next;
        for (const listener of [...listeners]) {
          if (listeners.has(listener)) notify(listener, next);
        }
      }
    } finally {
      pending.length = 0;
      notifying = false;
    }
  }
  const api: ObserverConnection = {
    url, connect, disconnect,
    subscribe(listener) {
      const subscription: Listener = value => listener(value);
      listeners.add(subscription);
      notify(subscription, status.value, true);
      return () => { listeners.delete(subscription); };
    },
  };
  return { api, report, status };
}
