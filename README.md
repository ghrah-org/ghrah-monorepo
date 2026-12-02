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

Observer 壳、Room 和输入框的 TypeScript 源码位于各自的 `src/`。运行 `pnpm -r typecheck` 可单独检查类型，`pnpm -r build` 也会检查类型，然后生成可由 Observer 直接发布的浏览器模块。构件通过 `@ghrah/observer-web/host` 引用宿主接口的类型。壳按 NodeTree 挂载构件，并在底部显示连接状态。

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm -r build
pnpm --filter @ghrah/observer-web exec playwright install chromium
pnpm --filter @ghrah/observer-web exec playwright test e2e/runtime.spec.ts
```

双后端 Counter 是独立实验。共享工作区中的实验仓位于 `experiments/2026-12-01-external-counter-component/`，运行与验收命令见该仓的 `README.md`。

## 启动固定 Agent 聊天

示例发行版在启动时装配单 Agent、Observer 和 Room。模型从当前用户的 Agentconf 读取。默认端点由 `ghrah-agent-runtime/agent.toml` 指定。如需使用其他端点，在 `ghrah-agent-runtime/agent.local.toml` 写入已有的端点名。

```toml
[model]
endpoint_name = "my-chat"
# agentconf_db_path = "/path/to/config.db"
```

配置只引用 Agentconf 端点，连接地址和密钥仍由 Agentconf 管理。从仓库根运行下面的命令。

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm -r build
uv run --locked ghrah-init --manifest examples/agent-room.toml
```

在启动回执的 `services.observer.details.observer_url` 打开 Room，输入文本即可聊天。默认数据位于 `.ghrah-data/agent-room/chat.sqlite3`，重启后继续读取同一会话。按 Ctrl+C 关闭系统。

示例清单把独立的 `room-composer` 挂在 Room 的 `composer` 插槽。带 `--control-socket` 启动后可用 `ghrah-initctl` 装卸 `room-composer`，同一页面的 Room 仍可读取已有对话。

## 启动 Project 管理

Subject 示例发行版以 Project 管理作为 Observer 根构件，可创建和归档项目，管理项目下的 Room，或关联已有本地目录作为 Workspace。

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm -r build
uv run --locked ghrah-init --manifest examples/subject-project.toml
```

打开启动回执里的 `services.observer.details.observer_url`。Workspace 表单接受已有本地目录的绝对路径。示例允许工作区内的目录，可通过清单里的 `workspace_roots` 配置其他目录根。解除关联保留原目录。管理记录保存在 `.ghrah-data/subject-project/project.sqlite3`。

Project 的 Scheme 挂载点为 `/scheme/project/default`。其他构件可通过发行版配置挂入 Project 根节点的 `project` 插槽，通过 `@ghrah/subject-project-web/project-slot` 引用选中项目的参数类型。

## 启动 Project 与 Core 能力管理

完成相同的安装和前端构建后，启动包含 Ability 的发行版。

```sh
uv run --locked ghrah-init --manifest examples/subject-abilities.toml
```

在 Project 第二列打开「实例管理」，再选择「能力管理」。Core 面板提供来源筛选、搜索、分组和排序。展开包卡片及版本后，可查看工具、Skill、MCP 快照和文件校验，并为 Core 中已存在的 Agent 管理授权与工具名绑定。

在清单的 `settings.core-abilities.ability_install_root` 中指定已有安装目录，示例默认使用 `.ghrah-data/abilities`。Core 读取 `<namespace>/<name>/<version>/ability.yaml` 及同级的 `<version>.lock.yaml`。安装或移除版本后，可点「重新加载能力包」。本地 Python Operation 由受信安装目录装配，Skill 正文、素材和参考文档按 Agent 授权读取。

Core 数据位于 `.ghrah-data/core-management/core.sqlite3`，包括能力版本摘要、授权和绑定。Subject 通过 `/scheme/ability/default` 读取当前可装配的能力候选，供 Agent 创建使用。该示例从空库启动时，Agent 下拉列表会显示「暂无 Agent」。

独立发行版可以使用 `ghrah-agent-runtime/core-management.toml` 只启动 Core Ability 和命名服务。启用管理构件时设置 `publish_web = true`，并通过发行版的 `ready_dependencies` 为 Core Ability 声明 Observer 依赖。

- `settings.core-abilities.filesystem_scopes` 以稳定 Agent ID 为键。每项配置绝对路径 `root` 和可选的 `writable`。装配写操作时还需设置 `filesystem_approval` 并授权 Core 调用该 Scheme 的 `approve_filesystem` 动作。
- `settings.core-abilities.mcp_servers` 按安装快照中的服务器名称配置。每项设置 Streamable HTTP 的 `url`，可用 `bearer_env` 指定凭证所在的环境变量。

Core 实现按职责分在 `agents/`、`communication/`、`ability/`、`mcp/`、`chat/` 与 `persistence/`。既有的 Python 导入路径继续可用。
