# ghrah-init

`ghrah-init` 在前台启动并监督一个真实内核进程。发行版的 `services` 列表选择开机服务。空服务图可用于单独验证启动、就绪和正常关闭。

在 `empty.toml` 中写入：

```toml
schema = 1
version = "0.3.0-dev"
services = []
```

运行 `uv run ghrah-init --manifest empty.toml`。内核握手并确认没有受管服务后，程序在标准输出写入一条 `ready` JSON 记录。按 Ctrl+C 或发送 SIGTERM 后，Init 等待内核确认停机并实际退出，再写入 `stopped` 记录。

内核提前退出、握手失败或关闭结果无法确认时，Init 以非零状态退出，并写入 `failed` 记录。标准输出上的事件各占一行，包含可确认的内核 PID 和退出状态。

带受管服务的运行示例见[运行 Observer 与 Counter](../README.md#运行-observer-与-counter)。指定 `--control-socket` 后，`ghrah-initctl` 可以查询状态并启用或停用已声明的服务。

## Project Agent 的期望状态

声明 `[project_agents]` 的发行版由 Init 在 Project 管理服务的 `data_dir` 中维护 `project-agent-desired.sqlite3`。启动或停止 Agent 时，Init 先保存 `running` 或 `stopped` 意图，再执行进程操作。Project Agent 详情的 `runtime` 同时返回 `desired_state` 和实际的 `phase`。新建及升级前已存在的 Agent 在首次显式启动前默认期望停止。

发行版重启时，Init 在初始服务就绪后恢复期望运行的 Agent。Project 管理服务通过 `check_agent_start` 按当前归属、归档状态和项目的 `on_restart` 策略核准恢复。默认策略 `resume` 恢复运行，`pause` 和 `drop` 分别记录暂停或跳过结果，保留启动意图。单个 Agent 恢复失败会留下诊断，其他服务继续启动。系统正常关停会回收进程并保留已保存的意图。运行期进程异常退出后，用户可从 Agent 详情重试启动或取消运行意图。
