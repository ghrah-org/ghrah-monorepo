import { computed, onUnmounted, shallowReadonly, shallowRef } from "vue";
import { connection } from "../connection.ts";
import { accepts, decodeDesktop, type Action, type Rejection, type Snapshot } from "./protocol.ts";

interface Notice {
  readonly action: Action;
  readonly error: Rejection | "INTERRUPTED";
}

/** 一个连接只接收本次会话的完整快照，不重放未确认命令。 */
export function useSession(confirmRestart: () => boolean) {
  const url = new URL("/observer/desktop/v1", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const { api, status, report } = connection(url.href, connect, disconnect);
  const snapshot = shallowRef<Snapshot>();
  const pending = shallowRef<{ request: number; action: Action }>();
  const notice = shallowRef<Notice>();
  const writable = computed(() => status.value === "connected" && pending.value === undefined);
  let socket: WebSocket | undefined;
  let sequence = 0;

  function receive(data: string) {
    const next = decodeDesktop(data);
    const previous = status.value === "connected" ? snapshot.value : undefined;
    if (!next || !accepts(previous, next, pending.value?.request)) {
      disconnect();
      report("invalid");
      return;
    }
    if (next.receipt && pending.value) {
      const { error } = next.receipt;
      if (error) notice.value = { action: pending.value.action, error };
      pending.value = undefined;
    }
    snapshot.value = next;
    report("connected");
  }

  function disconnect() {
    socket?.close();
    socket = undefined;
    if (pending.value) notice.value = { action: pending.value.action, error: "INTERRUPTED" };
    pending.value = undefined;
    report("disconnected");
  }

  function connect() {
    if (socket || (snapshot.value && !confirmRestart())) return;
    notice.value = undefined;
    report("connecting");
    const next = new WebSocket(url);
    socket = next;
    next.onmessage = event => { if (socket === next) receive(event.data); };
    next.onclose = () => { if (socket === next) disconnect(); };
  }

  function send(action: Action, target: string) {
    if (!writable.value || socket?.readyState !== WebSocket.OPEN || !snapshot.value) return;
    const { catalog, revision } = snapshot.value;
    pending.value = { request: ++sequence, action };
    notice.value = undefined;
    socket.send(JSON.stringify({ request: sequence, catalog, revision, action, target }));
  }
  connect();
  onUnmounted(disconnect);
  return {
    api, snapshot: shallowReadonly(snapshot), status: shallowReadonly(status), writable,
    notice: shallowReadonly(notice), dismiss: () => { notice.value = undefined; }, send, connect,
  };
}
