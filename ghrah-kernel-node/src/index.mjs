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

export async function connectWorker(payloads, args = process.argv.slice(2)) {
  const { values } = parseArgs({
    args,
    options: {
      "provider-fd": { type: "string" },
      "caller-fd": { type: "string" },
      credential: { type: "string" },
      enrollment: { type: "string" },
      "config-json": { type: "string" },
    },
  });
  const callerFd = Number(values["caller-fd"]);
  const providerFd = Number(values["provider-fd"]);
  if (![callerFd, providerFd].every((fd) => Number.isSafeInteger(fd) && fd >= 3) ||
      callerFd === providerFd || !values.credential || !values.enrollment) {
    throw new TypeError("缺少受管进程的连接参数");
  }
  const configuration = JSON.parse(values["config-json"]);
  if (!isRecord(configuration)) throw new TypeError("受信服务配置必须为 JSON 对象");

  const providerEndpoint = new Endpoint(providerFd);
  let caller;
  try {
    caller = new Caller(new Endpoint(callerFd), payloads);
    await caller.hello(values.credential);
    void caller.closed.then(() => providerEndpoint.close());
    return { providerEndpoint, caller, enrollment: values.enrollment, configuration };
  } catch (error) {
    providerEndpoint.close();
    await caller?.close();
    throw error;
  }
}
