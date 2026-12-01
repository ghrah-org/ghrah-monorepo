import { connectWorker, jsonPayloads, Provider, ProviderFault } from "@ghrah/kernel-node";
import { CounterStore } from "./store.mjs";

const schemes = [
  { name: "counter", contract: "ghrah.counter/v1", actions: ["read", "increment"] },
  { name: "lifecycle", contract: "ghrah.service-lifecycle/v1", actions: ["ready", "publish"] },
];

async function publish(caller, config, signal) {
  signal.throwIfAborted();
  const { handle_id: handle } = await caller.open(config.observer_target, { actions: ["register"] });
  try {
    signal.throwIfAborted();
    await caller.call(handle, "register", {
      component: config.service_id,
      target: config.counter_target,
      node: "counter.main",
      module: "counter.js",
      routes: [
        { method: "GET", path: "/api/counter", action: "read" },
        { method: "POST", path: "/api/counter/increment", action: "increment" },
      ],
    });
  } finally {
    await caller.closeReference(handle);
  }
}

async function run() {
  const { caller, configuration, enrollment, providerEndpoint } = await connectWorker(jsonPayloads);
  let store;
  try {
    const config = configuration;
    store = new CounterStore(config.data_dir);
    const provider = new Provider(providerEndpoint, {
      enrollment,
      schemes,
      payloads: jsonPayloads,
      open(context, path) {
        if (path !== "/") throw new ProviderFault("NOT_FOUND", "未知计数资源", "NO_EFFECT");
        const grants = config.entry_grants;
        if (!Object.hasOwn(grants, context.principal)) {
          throw new ProviderFault("ACCESS_DENIED", "主体没有该服务资源的显式许可", "NO_EFFECT");
        }
        return {
          result: "opened", provider_object_id: "counter", actions: schemes[0].actions,
          grant: { ...grants[context.principal], expiry: Infinity },
        };
      },
      async invoke(context, action, _arguments, signal) {
        signal.throwIfAborted();
        if (action === "read") return { value: { value: store.read() }, effect: "NO_EFFECT" };
        if (action === "increment") {
          return { value: { value: store.increment() }, effect: "EFFECT_OCCURRED" };
        }
        if (context.principal !== config.administrator) {
          throw new ProviderFault("ACCESS_DENIED", "需要系统管理权限", "NO_EFFECT");
        }
        if (action === "ready") return { value: { value: store.read() }, effect: "NO_EFFECT" };
        await publish(caller, config, signal);
        return { value: { published: true }, effect: "EFFECT_OCCURRED" };
      },
    });
    await provider.serve();
  } finally {
    providerEndpoint.close();
    store?.close();
    await caller.close();
  }
}

try {
  await run();
} catch (error) {
  console.error(`Counter.js: ${error.message}`);
  process.exitCode = 1;
}
