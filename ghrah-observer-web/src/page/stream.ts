import { decodeDirectory, type Directory } from "../directory.ts";
import type { ObserverConnectionState } from "../host-contract.ts";

/** 每个事件源在首个有效快照上选定版本。进程不变时，手动重连也不能倒退。 */
export function directoryStream(
  address: string,
  commit: (snapshot: Directory) => void,
  report: (state: ObserverConnectionState) => void,
  open = (url: string) => new EventSource(url),
) {
  const url = new URL(address);
  url.searchParams.set("schema", "2");
  let source: EventSource | undefined;
  let previous: Extract<Directory, { schema: 2 }> | undefined;
  const retired = new Set<string>();

  function accepts(next: Extract<Directory, { schema: 2 }>) {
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
    const current = open(url.href);
    source = current;
    let schema: 1 | 2 | undefined;
    current.onmessage = event => {
      if (source !== current) return;
      const next = decodeDirectory(event.data);
      if (next.status !== "ready" || (schema !== undefined && schema !== next.schema)
          || (next.schema === 2 && !accepts(next))) {
        report("invalid");
        return;
      }
      schema = next.schema;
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
