import type { ObserverConnection, ObserverHost, ObserverTextFiles } from "./host-contract.ts";

/** 仅在视图内部使用，不把创建文件会话的工厂交给构件。 */
export interface MountHost extends ObserverHost {
  openFiles?(lifetime: AbortSignal): ObserverTextFiles;
}

/** 发布撤回时同步解除订阅和借用。已派发写入的业务结果仍由服务判定。 */
export function viewHost(base: MountHost, root = true) {
  const cleanup = new Set<() => void>();
  const controller = new AbortController();
  const lifetime = controller.signal;

  function track(release: () => void) {
    if (lifetime.aborted) release();
    else cleanup.add(release);
    return () => { if (cleanup.delete(release)) release(); };
  }

  const connection = Object.freeze<ObserverConnection>({
    url: base.connection.url,
    connect() { if (!lifetime.aborted) base.connection.connect(); },
    disconnect() { if (!lifetime.aborted) base.connection.disconnect(); },
    subscribe(listener) {
      if (lifetime.aborted) return () => {};
      return track(base.connection.subscribe(state => {
        if (!lifetime.aborted) return listener(state);
      }));
    },
  });
  const host = Object.freeze<ObserverHost>({
    connection,
    contentId: base.contentId,
    files: root ? base.openFiles?.(lifetime) : undefined,
    setTabLabel: root && base.setTabLabel
      ? name => { if (!lifetime.aborted) base.setTabLabel!(name); } : undefined,
    get borrowed() { return !lifetime.aborted && base.borrowed; },
    get hosting() { return root && !lifetime.aborted && base.hosting; },
    get quote() {
      const accept = root && !lifetime.aborted && base.quote;
      return accept ? (text: string) => !lifetime.aborted && accept(text) : undefined;
    },
    offer: base.offer && (value => lifetime.aborted ? () => {} : track(base.offer!(value))),
    request(path, method, options) {
      if (options?.signal) return base.request(path, method, {
        ...options, signal: AbortSignal.any([options.signal, lifetime]),
      });
      return base.request(path, method, options);
    },
    upload(path, file, options) {
      return base.upload(path, file, { ...options,
        signal: options?.signal ? AbortSignal.any([options.signal, lifetime]) : lifetime,
      });
    },
  });
  function dispose() {
    if (lifetime.aborted) return;
    if (root) base.setTabLabel?.();
    for (const release of cleanup) release();
    cleanup.clear();
    controller.abort();
  }
  return { host, dispose };
}
