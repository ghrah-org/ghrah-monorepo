# ghrah-service-manager

服务管理器负责启动、监督和回收发行版服务。Init 在同一进程内管理系统引导和独立 Kernel 进程。具名实例由 `ghrah start <实例名>` 或 `ghrah distro start <实例名>` 启动。

## 直接启动兼容入口

`ghrah-init` 已弃用，兼容期内仍可在前台运行开发清单。空服务图可用于单独验证启动、就绪和正常关闭。

在 `empty.toml` 中写入：

```toml
schema = 1
version = "0.3.0-dev"
services = []
```

运行 `uv run ghrah-init --manifest empty.toml`。内核握手并确认没有受管服务后，程序在标准输出写入一条 `ready` JSON 记录。按 Ctrl+C 或发送 SIGTERM 后，Init 等待内核确认停机并实际退出，再写入 `stopped` 记录。

内核提前退出、握手失败或关闭结果无法确认时，Init 以非零状态退出，并写入 `failed` 记录。标准输出上的事件各占一行，包含可确认的内核 PID 和退出状态。

带受管服务的运行示例见[启动固定 Agent 聊天](../README.md#启动固定-agent-聊天)。指定 `--control-socket` 后，`ghrah-initctl` 可以查询状态或临时启停已声明的服务。

独立管理客户端 `ghrah-servicectl` 在同一套接字上使用协议 v2。`status` 显示清单开机选择、本次运行期望和实际阶段，`start` 与 `stop` 操作当次运行的普通服务。

```sh
ghrah-servicectl --socket /path/to/init.sock status
ghrah-servicectl --socket /path/to/init.sock start room-composer
```

## 启动新版发行版

工具链构建 [Subject Project 新版发行版](../examples/subject-project-v2/distribution.toml) 后，发布目录中包含 `runtime-plan.json` 和 `components/`。安装并运行具名实例使用 `ghrah distro install <实例名> --release <发布目录>` 和 `ghrah start <实例名>`。发行版 Schema 2 的 `system.init` 已弃用，兼容期内仍须填入本组件的 wheel 引用。

以下是安装代内部启动模块的诊断用法，需在已安装该代 wheel 和依赖的环境中运行。

```sh
python -m ghrah_service_manager --runtime-plan /path/to/release/runtime-plan.json \
  --data-root /path/to/subject-data --control-socket /path/to/init.sock
```

Init 在创建内核进程前核验组件摘要、安装的 wheel 和命名根声明。发布目录可整体移动。命名根随整实例启动和关闭，单独停用会被拒绝，意外退出时 Init 收束整实例。Subject Project 继续使用现有的 Observer 发布和路由。

## IPC 模式

在 Linux x86_64 上，内核和受管 Python Caller 默认使用非阻塞 Unix 流端点。其他已支持的宿主平台使用线程式缺省，Linux 的其他架构可显式选择非阻塞模式。内核通过 `GHRAH_KERNEL_IPC` 独立选用 `threaded` 或 `nonblocking`，在下一次受控重启时生效。

发行版清单可独立选择 Python Caller 的模式。`python_caller_ipc_default` 放在清单顶层，逐服务条目优先。以下 Linux 清单配置将 Python `module` 服务组切回线程式，并让 `observer` 使用非阻塞模式。

```toml
python_caller_ipc_default = "threaded"

[python_caller_ipc]
observer = "nonblocking"
```

从 `connect_worker()` 和 `ghrah_kernel.integration.entry` 发起的调用都使用这个模式。Project Agent 采用其声明的启动模板配置。Init 管理连接、各服务的 Provider 端点和 Node.js SDK 使用各自的接入方式。整组 Caller 回退时，将发行版默认值和显式非阻塞条目设为 `threaded` 后受控重启。

## Project Agent 的期望状态

声明 `[project_agents]` 的发行版由 Init 在 Project 管理服务的 `data_dir` 中维护 `project-agent-desired.sqlite3`。启动或停止 Agent 时，Init 先保存 `running` 或 `stopped` 意图，再执行进程操作。Project Agent 详情的 `runtime` 同时返回 `desired_state` 和实际的 `phase`。新建及升级前已存在的 Agent 在首次显式启动前默认期望停止。

发行版重启时，Init 在初始服务就绪后恢复期望运行的 Agent。Project 管理服务通过 `check_agent_start` 按当前归属、归档状态和项目的 `on_restart` 策略核准恢复。默认策略 `resume` 恢复运行，`pause` 和 `drop` 分别记录暂停或跳过结果，保留启动意图。单个 Agent 恢复失败会留下诊断，其他服务继续启动。系统正常关停会回收进程并保留已保存的意图。运行期进程异常退出后，用户可从 Agent 详情重试启动或取消运行意图。
