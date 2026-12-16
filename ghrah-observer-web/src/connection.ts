import { shallowRef } from "vue";
import type { ObserverConnection, ObserverConnectionState } from "./host-contract.ts";

export function connection(url: string, connect: () => void, disconnect: () => void) {
  const status = shallowRef<ObserverConnectionState>("connecting");
  const listeners = new Set<(value: ObserverConnectionState) => void>();
  function report(value: ObserverConnectionState) {
    if (status.value === value) return;
    status.value = value;
    for (const listener of listeners) listener(value);
  }
  const api: ObserverConnection = {
    url, connect, disconnect,
    subscribe(listener) {
      listeners.add(listener);
      listener(status.value);
      return () => { listeners.delete(listener); };
    },
  };
  return { api, report, status };
}
