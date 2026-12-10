import { readSync } from "node:fs";
import { parseArgs } from "node:util";
import { Caller } from "./caller.mjs";
import { Endpoint, isRecord } from "./wire.mjs";

export { Caller, KernelError } from "./caller.mjs";
export { Provider, ProviderFault } from "./provider.mjs";
export { Endpoint, ProtocolError } from "./wire.mjs";

export const jsonPayloads = {
  encode(value) {
    const text = JSON.stringify(value, (_key, item) => {
      if (typeof item === "number" && !Number.isFinite(item)) {
        throw new TypeError("JSON 数字必须有限");
      }
      return item;
    });
    if (text === undefined) throw new TypeError("业务载荷必须是 JSON 值");
    return Buffer.from(text, "utf8");
  },
  decode(data) {
    if (data === null) throw new TypeError("业务载荷不可用");
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(data));
  },
};

function readBootstrap() {
  const buffer = Buffer.alloc(128 * 1024);
  let length = 0;
  while (length < buffer.length) {
    const count = readSync(0, buffer, length, buffer.length - length, null);
    if (!count) break;
    const end = buffer.subarray(length, length + count).indexOf(10);
    if (end >= 0) return JSON.parse(new TextDecoder("utf-8", { fatal: true })
      .decode(buffer.subarray(0, length + end)));
    length += count;
  }
  throw new TypeError("Windows 受管启动记录超限或已截断");
}

export async function connectWorker(payloads, args = process.argv.slice(2)) {
  const { values } = parseArgs({
    args,
    options: {
      "provider-fd": { type: "string" },
      "caller-fd": { type: "string" },
      credential: { type: "string" },
      enrollment: { type: "string" },
      "config-json": { type: "string" },
      "windows-bootstrap": { type: "boolean" },
    },
  });
  let launch;
  if (process.platform === "win32") {
    if (!values["windows-bootstrap"] || Object.keys(values).length !== 1) {
      throw new TypeError("Windows 受管组件需要私有启动管道");
    }
    launch = readBootstrap();
    if (typeof launch?.provider !== "string" || typeof launch.caller !== "string") {
      throw new TypeError("缺少 Windows 受管连接地址");
    }
  } else {
    const provider = Number(values["provider-fd"]);
    const caller = Number(values["caller-fd"]);
    if (values["windows-bootstrap"] ||
        ![provider, caller].every((fd) => Number.isSafeInteger(fd) && fd >= 3)) {
      throw new TypeError("缺少受管进程的连接描述符");
    }
    launch = { provider, caller, credential: values.credential, enrollment: values.enrollment,
      configuration: JSON.parse(values["config-json"]) };
  }
  if (launch.provider === launch.caller || typeof launch.credential !== "string" ||
      !launch.credential || typeof launch.enrollment !== "string" || !launch.enrollment ||
      !isRecord(launch.configuration)) {
    throw new TypeError("无效的受管启动记录");
  }

  const connect = (address) => typeof address === "string" ? Endpoint.connectPipe(address) : new Endpoint(address);
  const providerEndpoint = await connect(launch.provider);
  let caller;
  try {
    caller = new Caller(await connect(launch.caller), payloads);
    await caller.hello(launch.credential);
    void caller.closed.then(() => providerEndpoint.close());
    return { providerEndpoint, caller, enrollment: launch.enrollment, configuration: launch.configuration };
  } catch (error) {
    providerEndpoint.close();
    await caller?.close();
    throw error;
  }
}
