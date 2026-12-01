# ghrah-init

`ghrah-init` 在前台启动并监督一个真实内核进程。当前支持服务列表为空的发行版，可用于验证启动、就绪和正常关闭。

在 `empty.toml` 中写入：

```toml
schema = 1
version = "0.3.0-dev"
services = []
```

运行 `uv run ghrah-init --manifest empty.toml`。内核握手并确认没有受管服务后，程序在标准输出写入一条 `ready` JSON 记录。按 Ctrl+C 或发送 SIGTERM 后，Init 等待内核确认停机并实际退出，再写入 `stopped` 记录。

内核提前退出、握手失败或关闭结果无法确认时，Init 以非零状态退出，并写入 `failed` 记录。标准输出上的事件各占一行，包含可确认的内核 PID 和退出状态。
