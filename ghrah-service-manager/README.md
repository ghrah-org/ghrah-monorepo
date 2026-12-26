# ghrah-service-manager

服务管理器负责启动、监督和回收发行版服务。Init 在同一进程内管理系统引导和独立 Kernel 进程。具名实例由 `ghrah start <实例名>` 或 `ghrah distro start <实例名>` 启动。

## 管理实例和服务

从源码构建 ghrah 上游主发行版后，可用生成的发布目录安装具名实例。下例以发行版 ID `ghrah` 作为本地实例名。

```sh
ghrah distro install ghrah --release ./dist/ghrah
ghrah start ghrah
ghrah distro ghrah service status
ghrah distro ghrah service stop room-composer
ghrah distro ghrah service disable room-composer
```

`status` 返回开机选择及来源、本次运行期望和实际阶段。`start` 与 `stop` 修改当次运行。 `enable` 与 `disable` 保存下次开机的实例覆盖，当前进程保持原状态。开机覆盖位于有效数据根的 `init/service-policy.sqlite3`，候选安装代预检与实际启动按相同规则合并覆盖和发行版的 `boot.enabled`。命名根和负责 Project Agent 恢复的 Subject 参与开机校验。

显式套接字可以使用安装代提供的独立客户端。

```sh
ghrah-servicectl --socket /path/to/init.sock status
```

工具链从发行版所选的 `ghrah-service-manager` 组件解析引导 wheel。代内 Init 在创建 Kernel 前核验运行描述及相关制品，并通过 `ready`、`stopped` 或 `failed` JSON 回执报告生命周期。 [上游主发行版源码安装](../README.md#从源码安装-ghrah-上游主发行版)

## IPC 模式

在 Linux x86_64 上，内核和受管 Python Caller 默认使用非阻塞 Unix 流端点。其他已支持的宿主平台使用线程式缺省，Linux 的其他架构可显式选择非阻塞模式。内核通过 `GHRAH_KERNEL_IPC` 独立选用 `threaded` 或 `nonblocking`，在下一次受控重启时生效。

安装代可在启动环境设置 `GHRAH_MAPPING_ADMISSION=disabled` 关闭 Shared Mapping 接纳，并用 `GHRAH_MAPPING_DRAIN_MS` 配置排空上界。正常退出时 Init 先为数据面发起最多 500 ms 的排空，再关闭服务图。内核停机回执的 `shared_mapping` 字段报告排空结果和仍在账的占用。

发行版清单可独立选择 Python Caller 的模式。`system.python_caller_ipc` 设置默认值，逐服务条目优先。以下 Linux 清单配置将 Python `module` 服务组切回线程式，并让 `observer` 使用非阻塞模式。

```toml
[system]
python_caller_ipc = "threaded"

[services.observer]
python_caller_ipc = "nonblocking"
```

从 `connect_worker()` 和 `ghrah_kernel.integration.entry` 发起的调用都使用这个模式。Project Agent 采用其声明的启动模板配置。Init 管理连接、各服务的 Provider 端点和 Node.js SDK 使用各自的接入方式。整组 Caller 回退时，将发行版默认值和显式非阻塞条目设为 `threaded` 后受控重启。

## Project Agent 的期望状态

声明 `[project_agents]` 的发行版由 Init 在 Project 管理服务的 `data_dir` 中维护 `project-agent-desired.sqlite3`。启动或停止 Agent 时，Init 先保存 `running` 或 `stopped` 意图，再执行进程操作。Project Agent 详情的 `runtime` 同时返回 `desired_state` 和实际的 `phase`。新建及升级前已存在的 Agent 在首次显式启动前默认期望停止。

发行版重启时，Init 在初始服务就绪后恢复期望运行的 Agent。Project 管理服务通过 `check_agent_start` 按当前归属、归档状态和项目的 `on_restart` 策略核准恢复。默认策略 `resume` 恢复运行，`pause` 和 `drop` 分别记录暂停或跳过结果，保留启动意图。单个 Agent 恢复失败会留下诊断，其他服务继续启动。系统正常关停会回收进程并保留已保存的意图。运行期进程异常退出后，用户可从 Agent 详情重试启动或取消运行意图。

### 无版本运行意图库的离线迁移

Init 以 SQLite 的 `application_id`（GHAI）和 `user_version`（1）识别意图库。`--check` 和正式启动都拒绝无版本库、未知版本或不匹配的结构。请先核实旧库确实来自该实例的 Init，再停机并将完整、已关闭的旧库按原名复制到单独的私有目录。若仍有 SQLite 日志或共享内存文件，请先用匹配的旧程序完成恢复，保留所有原文件。

```sh
uv run python -m ghrah_service_manager.migrate_agent_intents --copy-dir /path/to/offline-copy
```

工具只接受旧格式，在副本旁新建 `project-agent-desired.sqlite3.bak`，核对迁移前后的每对身份与总数后才替换副本。失败时保留原库，重新尝试请另取副本。确认结果后，在停机状态下将新库放回同一实例的数据目录，核对文件权限并重新预检。备份须留在实例外。回退时一并恢复旧程序与迁移前的库，先核对迁移后新增的意图变更。

## 验证原生内核与服务图

在 Linux x86_64 GNU 上，运行计划 4 支持 `kernel-only` 空图和 `core-minimal`、`agent-room`、`subject-project`、`subject-abilities`、`ghrah` 五种服务图。非空图由 Python SDK 提供命名服务。管理连接使用系统解析范围，不持有命名根句柄。服务启动前的快照应为空，关机时逐项核对终态记录和退出码。旧计划 2 和 3 仍由本代 Python 启动。不能用环境变量指定另一个内核。

管理器先检查代内包与文件，再比对实际进程映像和管理会话。就绪回执的 `version` 表示发行版版本，`kernel` 记录后端、包、制品版本、修订和程序摘要，`handshake` 记录已确认的控制权限和初始快照。尚未通过身份核验时，失败回执只标明 `expected_kernel`。不会自动启动备用内核。

在可信的独立空图安装代上运行以下命令。脚本在临时实例目录启动真实进程，检查正常关停、错误配置、缺失程序、进程早退和管理连接断开。缺失程序的操作仅作用于临时副本。不要采集或发布原始命令行，控制凭证由管理器通过启动参数交接。

```sh
python -IB tools/check_native_boot.py --generation "$GHRAH_HOME/kernel-only/current"
```
