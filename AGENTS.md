# ghrah v0.3.0 工作区

- [ghrah-kernel](ghrah-kernel/README.md) 保留 Python 微内核、服务监督者和结构化消息 SDK 的冻结副本。
- `ghrah-service-manager/` 保留系统引导、服务生命周期与控制接口的冻结副本。后续开发在独立仓 `ghrah-service-manager` 进行。
- Observer 后端、应用接口、Web 桌面、主题和 Tauri 宿主已移交 `ghrah-observer`。本树保留历史构建副本。
- `text-editor/` 保留可选桌面应用的冻结副本，使用 Observer 的标签、文件和选区接口。
- `ghrah-kernel-node/` 保留通用 Node.js Caller 和 Provider 的冻结副本。
- `ghrah-core/` 保留 Agent 执行、消息、持久化和能力管理的冻结副本。后续开发在独立仓 `ghrah-core` 进行。
- `ghrah-subject/` 保留项目、Room、Workspace、Agent 模板管理及项目工作进程的冻结副本。
- `ghrah-agent-room-example/` 提供固定 Agent 和聊天 Room，发行版清单位于 `examples/agent-room-v2/`。
- `ghrah-agentconf-client/` 保留实例模型配置、只读 LLM 端点目录和设置构件的冻结副本。

## 已移交的应用

下列目录已停止接收源码、测试、声明和配方改动。目录内的移交前说明仅供追溯。旧构建和兼容性测试仍可读取这些副本。保留原始目录直至下游迁出，禁止双向同步。

| 本仓冻结目录 | 唯一维护仓与接管提交 | 交付内容 |
| --- | --- | --- |
| `ghrah-kernel/`、`ghrah-kernel-node/`、`contracts/kernel/`、`scripts/kernel_consumers/`、`scripts/verify_kernel_consumers.py`、`scripts/verify_rpc_interop.py` | `ghrah-kernel` 的 `main@cf0e2be5` | Python 内核、两端 SDK、命名服务及配方、共同契约、双内核进程对照与跨语言联验 |
| `ghrah-service-manager/` | `ghrah-service-manager` 的 `main@e74635c3` | Init、服务控制、运行意图、开机策略、内核入口、声明校验与规则导出、启动样本和系统包 `ghrah-service-manager` |
| `ghrah-core/` | `ghrah-core` 的 `main@750a5038` | 运行包 `ghrah-core`、可选 `core-ability-web`、能力服务、Python 接口与历史查询协议，沿用 `ghrah` 命名空间和原数据路径 |
| `contracts/observer/`、`ghrah-observer-backend/`、`ghrah-observer-web/`、`ghrah-web-style/`、`ghrah/observer-web.toml` | `ghrah-observer` 的 `main@0d73c89d` | 发布客户端、宿主类型、服务声明、默认主题和系统包 `ghrah-observer-backend`、`ghrah-observer` |
| `ghrah-observer-tauri/`、`observer-desktop.toml`、`scripts/export_desktop.py` | `ghrah-observer` 的 `main@0d73c89d` | 原生宿主、文件授权、安装和更新入口。已接收 `feat/linux-desktop-deps@affdedb5` 的 WebKit 修复，旧树继续保留原版本 |
| `ghrah-subject/` | `ghrah-agent` 的 `main@9749cb7e` | 服务 `ghrah-subject`、界面 `subject-project-web` 和 Workspace 能力定义，沿用模块名、服务身份与数据路径 |
| `ghrah-agentconf-client/` | `ghrah-agentconf-client` 的 `main@e3bf1113` | 服务 `ghrah-agentconf-client` 和设置页 `agentconf-settings-web`，通用 SDK 和数据库仍归 `agentconf` |
| `text-editor/` | `text-editor` 的 `main@4e44b6c3` | 可选应用 `text-editor`，应用加载和文件授权仍由对应宿主维护 |

后续改动从对应独立仓最新的 `main` 开始。发行组合通过锁定的提交或制品接收更新。

内核冻结范围覆盖原仓所有工作树，包括 `feat/kernel-sdk-delivery` 和 `feat/kernel-artifact-parity`。最后一版源码为 `f1960ac5`。Rust 宿主仍由独立仓 `ghrah-kernel-rs` 的 `production` 分支维护。安装代切换和发行版性能评估随原发行工程保留。

服务管理器的冻结范围覆盖原仓所有工作树，包括 `feat/service-manager-delivery`。旧组合保留兼容适配器。新组合由项目服务声明启动输入。内核联验锁定所用的管理器和夹具，规则变更由管理器导出后交给 mei 和工具链分别接收。

Core 的冻结范围覆盖原仓所有工作树，包括 `feat/core-delivery`。独立仓维护两份配方及 Python 和 Node 协议测试。下面的旧组合检查仍可读取本树的副本。

Observer 的冻结范围也适用于旧交付及桌面依赖工作树。原仓仍维护根级共享配置、旧组合的集中配方、示例声明和历史构建入口。独立仓自行维护所需的 TypeScript 配置和许可证副本。整包选版与分发归发行仓，实例事务归工具链。

## 开发与验收

- 使用 uv、Python 3.15.x 和 pnpm 12。默认 Python 补丁版本见 `.python-version`，依赖锁在仓库根维护。
- 公开 Python 函数带类型标注与中文 docstring。测试使用 pytest，测试目录按被测模块组织。
- 生产 Python 文件的设计预算为 400 行，CI 上限为 600 行。测试文件的设计预算为 600 行，CI 上限为 800 行。按文件全部物理行计数。
- 领域数据、业务策略和 UI 归内核之外的组件。共享事实只有一个权威写者，其他副本由权威派生且可重建。
- Observer 壳、Room 与输入框使用严格 TypeScript。已登记构件通过 `@ghrah/observer-web/host` 引用宿主类型，构建产物统一使用 Observer 提供的 Vue 运行时。
- 设计、任务和诊断文档维护在工作区的 `dev-docs/`。产品代码、代码注释和提交信息不引用计划文档的节点或阶段。
- 提交使用 Conventional Commits 和中文描述，例如 `fix(kernel): 修正服务收尾`。

```sh
uv sync --locked
uv run python ghrah-kernel/tools/check_file_lengths.py ghrah-kernel ghrah-service-manager ghrah-observer-backend ghrah-core ghrah-subject ghrah-agentconf-client
uv run ruff check ghrah-kernel ghrah-service-manager ghrah-observer-backend ghrah-core ghrah-subject ghrah-agentconf-client
uv run ruff format --check ghrah-kernel ghrah-service-manager ghrah-observer-backend ghrah-core ghrah-subject ghrah-agentconf-client
uv run pytest ghrah-kernel ghrah-service-manager ghrah-observer-backend ghrah-core ghrah-subject ghrah-agentconf-client -q -W error -o faulthandler_timeout=30
uv build --all-packages
pnpm install --frozen-lockfile
pnpm -r build
pnpm --filter @ghrah/observer-web --filter @ghrah/text-editor --filter @ghrah/subject-web test:unit
pnpm --filter @ghrah/kernel-node test
pnpm --filter @ghrah/observer-web exec playwright test
```
