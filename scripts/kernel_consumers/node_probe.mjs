// SPDX-License-Identifier: Apache-2.0
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { connectWorker, jsonPayloads, Provider, ProviderFault } from "@ghrah/kernel-node";

const schemes = [
  { name: "lifecycle", contract: "ghrah.service-lifecycle/v1", actions: ["ready"] },
  { name: "probe", contract: "experiment.sdk-probe/v1", actions: ["echo", "delay"] },
];
const { caller, configuration, enrollment, providerEndpoint } = await connectWorker(jsonPayloads);
const provider = new Provider(providerEndpoint, {
  enrollment, schemes, payloads: jsonPayloads,
  open({ principal }, path) {
    const grant = configuration.entry_grants[principal];
    if (!grant || path !== "/") throw new ProviderFault("ACCESS_DENIED", "缺少入口授权", "NO_EFFECT");
    return {
      result: "opened", provider_object_id: "probe", actions: ["echo", "delay"],
      grant: { ...grant, expiry: Infinity },
    };
  },
  async invoke({ principal }, action, value) {
    if (action === "ready") {
      const { handle_id } = await caller.open("/sdk-probe/python", { actions: ["echo"] });
      try {
        const call = await caller.invoke(handle_id, "echo", {
          id: "node-to-python", data: "AAH/QA==", principal: "untrusted",
        });
        try {
          const receipt = await caller.wait(call);
          await writeFile(join(configuration.exchange, "receipt.json"), JSON.stringify(receipt));
        } finally {
          await caller.closeReference(call);
        }
      } finally {
        await caller.closeReference(handle_id);
      }
      return { value: { status: "ready" }, effect: "NO_EFFECT" };
    }
    return {
      value: { id: value.id, data: value.data, principal, service: configuration.service_id },
      effect: "NO_EFFECT",
    };
  },
});
try {
  await provider.serve();
} finally {
  await caller.close();
}
