import { decodeDirectory, type Directory } from "../directory.ts";
import type { ObserverConnectionState } from "../host-contract.ts";

/** 进程不变时，手动重连也不能倒退。 */
export function directoryStream(
  address: string,
  commit: (snapshot: Directory) => void,
  report: (state: ObserverConnectionState) => void,
  open = (url: string) => new EventSource(url),
) {
  let source: EventSource | undefined;
  let previous: Directory | undefined;
  const retired = new Set<string>();

  function accepts(next: Directory) {
    if (retired.has(next.epoch)) return false;
    if (previous?.epoch === next.epoch) {
      if (next.revision < previous.revision) return false;
      if (next.revision === previous.revision) return JSON.stringify(next.nodes) === JSON.stringify(previous.nodes);
      // 同一次发布的制品、身份和位置不能随修订变化。
      const known = new Map(previous.nodes.map(node => [node.publication, node]));
      for (const node of next.nodes) {
        const old = known.get(node.publication);
        // 父实例可能单独换代，父引用随当前目录重新投影。
        if (old && (old.id !== node.id || old.owner !== node.owner || old.slot !== node.slot
          || old.component !== node.component || old.module !== node.module)) return false;
      }
    } else if (previous) retired.add(previous.epoch);
    previous = next;
    return true;
  }

  function connect() {
    if (source) return;
    const current = open(address);
    source = current;
    current.onmessage = event => {
      if (source !== current) return;
      const next = decodeDirectory(event.data);
      if (next.status !== "ready" || !accepts(next)) {
        report("invalid");
        return;
      }
      commit(next);
      report("connected");
    };
    current.onerror = () => {
      if (source !== current) return;
      if (current.readyState === 2) {
        source = undefined;
        report("disconnected");
      } else report("reconnecting");
    };
    report("connecting");
  }

  function close() {
    const old = source;
    source = undefined;
    old?.close();
  }
  return { connect, close };
}
