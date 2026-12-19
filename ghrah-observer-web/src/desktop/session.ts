import { computed, onUnmounted, shallowReadonly, shallowRef } from "vue";
import { connection } from "../connection.ts";
import { accepts, type Rejection } from "./protocol.ts";
import { decodeTopology, encodeCommand, type DesktopSnapshot, type Operation } from "./topology.ts";

type Action = Operation["action"];

interface Notice {
  readonly action: Action;
  readonly error: Rejection | "INTERRUPTED" | "LAUNCH_FAILED";
}

/** 一个连接只接收本次会话的完整快照，不重放未确认命令。 */
export function useSession(confirmRestart: () => boolean) {
  const url = new URL("/observer/desktop/v1", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const { api, status, report } = connection(url.href, connect, disconnect);
  const snapshot = shallowRef<DesktopSnapshot>();
  const pending = shallowRef<{ request: number; action: Action }>();
  const notice = shallowRef<Notice>();
  const writable = computed(() => status.value === "connected" && pending.value === undefined);
  let socket: WebSocket | undefined;
  let sequence = 0;

  function receive(data: string) {
    const next = decodeTopology(data);
    const previous = status.value === "connected" ? snapshot.value : undefined;
    if (!next || !accepts(previous, next, pending.value?.request)) {
      stop("invalid");
      return;
    }
    if (next.receipt && pending.value) {
      const { error } = next.receipt;
      if (error) notice.value = { action: pending.value.action, error };
      pending.value = undefined;
    }
    if (next.launchFailed) notice.value = { action: "launch", error: "LAUNCH_FAILED" };
    snapshot.value = next;
    report("connected");
  }

  function disconnect() { stop("disconnected"); }

  function stop(state: "disconnected" | "invalid") {
    socket?.close();
    socket = undefined;
    if (pending.value) notice.value = { action: pending.value.action, error: "INTERRUPTED" };
    pending.value = undefined;
    report(state);
  }

  function connect() {
    if (socket || (snapshot.value && !confirmRestart())) return;
    notice.value = undefined;
    report("connecting");
    const next = new WebSocket(url);
    socket = next;
    next.onmessage = event => { if (socket === next) receive(event.data); };
    next.onclose = event => {
      if (socket === next) stop(event.code === 1008 ? "invalid" : "disconnected");
    };
  }

  function send(operation: Operation) {
    if (!writable.value || socket?.readyState !== WebSocket.OPEN || !snapshot.value) return;
    pending.value = { request: ++sequence, action: operation.action };
    notice.value = undefined;
    socket.send(encodeCommand(snapshot.value, sequence, operation));
  }
  connect();
  onUnmounted(disconnect);
  return {
    api, snapshot: shallowReadonly(snapshot), status: shallowReadonly(status), writable,
    notice: shallowReadonly(notice), dismiss: () => { notice.value = undefined; }, send, connect,
  };
}
