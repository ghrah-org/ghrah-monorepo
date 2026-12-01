import { connectWorker, jsonPayloads, Provider } from "../../../../ghrah-kernel-node/src/index.mjs";

const { caller, configuration, enrollment, providerEndpoint } = await connectWorker(jsonPayloads);
const schemes = [
  { name: "probe", contract: "test.probe/v1", actions: ["read"] },
  { name: "lifecycle", contract: "ghrah.service-lifecycle/v1", actions: ["ready", "publish"] },
];

const provider = new Provider(providerEndpoint, {
  enrollment,
  schemes,
  payloads: jsonPayloads,
  open({ principal }, path) {
    const grant = configuration.entry_grants[principal];
    if (!grant || path !== "/") return { result: "denied" };
    return {
      result: "opened", provider_object_id: "probe", actions: ["read"],
      grant: { ...grant, expiry: Infinity },
    };
  },
  async invoke(_context, action) {
    if (action === "publish") {
      const { handle_id: handle } = await caller.open("/observer", { actions: ["register"] });
      try {
        await caller.call(handle, "register", {
          component: "probe", target: "/probe", node: "probe.main", module: "probe.js",
          routes: [{ method: "GET", path: "/api/probe", action: "read" }],
        });
      } finally {
        await caller.closeReference(handle);
      }
      return { value: { published: true }, effect: "EFFECT_OCCURRED" };
    }
    return { value: { status: "ready" }, effect: "NO_EFFECT" };
  },
});

try {
  await provider.serve();
} finally {
  await caller.close();
}
