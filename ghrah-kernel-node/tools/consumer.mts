// SPDX-License-Identifier: Apache-2.0
import { Caller, Endpoint, KernelError, ProtocolError, Provider, ProviderFault,
  connectWorker, jsonPayloads, type Payloads, type Port } from "@ghrah/kernel-node";

async function consume(port: Port, codec: Payloads<number>) {
  const caller = new Caller(port, codec);
  const { handle_id } = await caller.open("/counter");
  const opening: Promise<string> = caller.invoke(handle_id, "add", 2);
  // @ts-expect-error 只有编解码器支持的值可以发送。
  caller.invoke("counter", "add", "2");
  const provider = new Provider(port, {
    enrollment: "test", schemes: [{ name: "counter", contract: "counter/v1", actions: ["add"] }],
    payloads: codec,
    open: () => ({}),
    async invoke(context, _action, value, signal) {
      const sub = await caller.invoke(handle_id, "add", value);
      try {
        await caller.wait(sub, 1000, { context });
      } finally {
        await caller.closeReference(sub);
      }
      await caller.call(handle_id, "add", value, { context });
      // @ts-expect-error 调用参数不具备活跃处理器的上下文。
      await caller.call(handle_id, "add", value, { context: { invocation_id: "body" } });
      if (signal.aborted) throw new ProviderFault("CANCELLED", context.invocation_id);
      return { effect: "NO_EFFECT", value: value + 1 };
    },
  });
  return { provider, opening, connectWorker, Endpoint, KernelError, ProtocolError, jsonPayloads };
}
