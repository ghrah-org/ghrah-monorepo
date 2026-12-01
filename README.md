# ghrah v0.3.0

参伍以变，错综其数

v0.3.0 正在独立的推进实施，

当前提供 [ghrah-kernel](ghrah-kernel/README.md)、[ghrah-init](ghrah-init/README.md)，以及 Observer 和 Counter 运行示例。内核负责进程与访问机制，Init 启动和关闭系统。

使用 Python 3.15.x 和 uv，在仓库根目录执行：

```sh
uv sync --locked
uv run pytest ghrah-kernel ghrah-init -q
uv build --all-packages
```

[空服务图启动说明](ghrah-init/README.md)提供最小清单和运行命令。跨进程测试使用 Unix 本地 IPC。

## Observer 与树外组件

Observer 后端接收运行期登记，Web 壳按目录渲染构件。仓内浏览器测试用最小 Node Provider 验证装载、路由调用与撤回。

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm -r build
pnpm --filter @ghrah/observer-web exec playwright install chromium
pnpm --filter @ghrah/observer-web exec playwright test e2e/runtime.spec.ts
```

双后端 Counter 是独立实验。共享工作区中的实验仓位于 `experiments/2026-12-01-external-counter-component/`，运行与验收命令见该仓的 `README.md`。
