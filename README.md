# ghrah v0.3.0

参伍以变，错综其数

v0.3.0 正在独立的推进实施，

当前提供 [ghrah-kernel](ghrah-kernel/README.md) 和 [ghrah-init](ghrah-init/README.md)。内核负责进程与访问机制，Init 启动和关闭系统。

使用 Python 3.15.x 和 uv，在仓库根目录执行：

```sh
uv sync --locked
uv run pytest ghrah-kernel ghrah-init -q
uv build --all-packages
```

[空服务图启动说明](ghrah-init/README.md)提供最小清单和运行命令。跨进程测试使用 Unix 本地 IPC。
