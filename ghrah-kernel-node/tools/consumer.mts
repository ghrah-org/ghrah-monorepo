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
    invoke(context, _action, value, signal) {
      if (signal.aborted) throw new ProviderFault("CANCELLED", context.invocation_id);
      return { effect: "NO_EFFECT", value: value + 1 };
    },
  });
  return { provider, opening, connectWorker, Endpoint, KernelError, ProtocolError, jsonPayloads };
}
