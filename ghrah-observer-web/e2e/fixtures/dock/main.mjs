import { connectWorker, jsonPayloads, Provider } from "../../../../ghrah-kernel-node/src/index.mjs";

const { caller, configuration, enrollment, providerEndpoint } = await connectWorker(jsonPayloads);
const schemes = [
  { name: "dock", contract: "test.dock/v1", actions: ["read"] },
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
      result: "opened", provider_object_id: "dock", actions: ["read"],
      grant: { ...grant, expiry: Infinity },
    };
  },
  async invoke(_context, action) {
    if (action === "publish") {
      const { handle_id: handle } = await caller.open("/observer", { actions: ["register"] });
      try {
        await caller.call(handle, "register", {
          component: "dock", node: "dock.contributions", module: "dock.js", routes: [],
          contributions: [
            { point: "instance.dock", id: "quality", label: "质检", order: 20, icon: "QualityGlyph", view: "QualityPanel" },
            { point: "instance.dock", id: "evolution", label: "自进化", order: 10, icon: "EvolutionGlyph", view: "EvolutionPanel" },
            { point: "instance.dock", id: "bad-export", label: "坏导出", order: 30, icon: "MissingGlyph", view: "MissingPanel" },
            { point: "project.tools", id: "other-point", label: "别处", order: 1, icon: "EvolutionGlyph", view: "EvolutionPanel" },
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
