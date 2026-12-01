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

## 运行 Observer 与 Counter

使用 Node 26 或更高版本构建 Web 壳和 Counter 构件。在仓库根目录运行：

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm --filter @ghrah/observer-web --filter @ghrah/counter-web build
mkdir -p .ghrah-data
uv run ghrah-init --manifest examples/observer-counter.toml --control-socket .ghrah-data/control.sock
```

从 `ready` 回执中的 `services.observer.details.observer_url` 打开 Observer，再从另一个终端装载或卸载 Counter。

```sh
uv run ghrah-initctl --socket .ghrah-data/control.sock enable counter
uv run ghrah-initctl --socket .ghrah-data/control.sock disable counter
```

点击 `+1` 后，Counter 把提交的值保存在 `.ghrah-data/counter/counter.json`。回到 Init 终端按 Ctrl+C 关闭系统。

### 使用 Node.js 后端

Node.js 版使用同一页面和装卸命令。构建需要 C 编译器与 Node-API 头文件，供计数后端使用与 Python 版相同的文件锁。若头文件位于自定义目录，在构建时设置 `NODE_INCLUDE_DIR`。

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm -r build
mkdir -p .ghrah-data
uv run ghrah-init --manifest examples/observer-counter-node.toml --control-socket .ghrah-data/control.sock
```

用 `uv run ghrah-initctl --socket .ghrah-data/control.sock enable counter` 加载后端时，Kernel 直接启动 Node.js 进程。示例的计数文件位于 `.ghrah-data/counter-node/counter.json`。两版设置同一个 `data_dir` 后可依次接管已有计数。
