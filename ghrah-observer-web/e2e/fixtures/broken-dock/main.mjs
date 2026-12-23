import { connectWorker, jsonPayloads, Provider } from "../../../../ghrah-kernel-node/src/index.mjs";

const { caller, configuration, enrollment, providerEndpoint } = await connectWorker(jsonPayloads);
const schemes = [
  { name: "broken", contract: "test.broken-dock/v1", actions: ["read"] },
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
      result: "opened", provider_object_id: "broken", actions: ["read"],
      grant: { ...grant, expiry: Infinity },
    };
  },
  async invoke(_context, action) {
    if (action === "publish") {
      const { handle_id: handle } = await caller.open("/observer", { actions: ["register"] });
      try {
        await caller.call(handle, "register", {
          component: "broken", node: "broken.contributions", module: "broken.js", routes: [],
          contributions: [
            { point: "instance.dock", id: "unavailable", label: "不可用模块", order: 40, icon: "BrokenGlyph", view: "BrokenPanel" },
          ],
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
