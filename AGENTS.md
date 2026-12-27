# ghrah v0.3.0 工作区

- [ghrah-kernel](ghrah-kernel/README.md) 提供微内核、服务监督者和结构化消息 SDK。
- [ghrah-service-manager](ghrah-service-manager/README.md) 提供系统引导、服务生命周期和停机收尾。
- `ghrah-observer-backend/` 与 `ghrah-observer-web/` 提供运行期登记、同源 HTTP 入口和 Web 壳。
- `text-editor/` 保留可选桌面应用的冻结副本，使用 Observer 的标签、文件和选区接口。
- `ghrah-kernel-node/` 提供通用 Node.js Caller 和 Provider 接入层。
- `ghrah-core/` 持有 Agent 与消息事实。
- `ghrah-subject/` 保留项目、Room、Workspace、Agent 模板管理及项目工作进程的冻结副本。
- `ghrah-agent-room-example/` 提供固定 Agent 和聊天 Room，发行版清单位于 `examples/agent-room-v2/`。
- `ghrah-agentconf-client/` 保留实例模型配置、只读 LLM 端点目录和设置构件的冻结副本。

## 已移交的应用

下列目录已停止接收源码、测试、声明和配方改动。目录内的移交前说明仅供追溯。旧构建和兼容性测试仍可读取这些副本。保留原始目录直至下游迁出，禁止双向同步。

| 本仓冻结目录 | 唯一维护仓与接管提交 | 交付内容 |
| --- | --- | --- |
| `ghrah-subject/` | `ghrah-agent` 的 `main@9749cb7e` | 服务 `ghrah-subject`、界面 `subject-project-web` 和 Workspace 能力定义，沿用模块名、服务身份与数据路径 |
| `ghrah-agentconf-client/` | `ghrah-agentconf-client` 的 `main@e3bf1113` | 服务 `ghrah-agentconf-client` 和设置页 `agentconf-settings-web`，通用 SDK 和数据库仍归 `agentconf` |
| `text-editor/` | `text-editor` 的 `main@4e44b6c3` | 可选应用 `text-editor`，应用加载和文件授权仍由对应宿主维护 |

后续改动从对应独立仓最新的 `main` 开始。发行组合通过锁定的提交或制品接收更新。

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
