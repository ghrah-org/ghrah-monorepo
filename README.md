# ghrah

参伍以变，错综其数

九夏/ghrah 是一个多智能体运行时（Multi-Agent System）

为持久化、可观察、受权限治理的多 agent 协作提供运行时：

- **Core**（`ghrah-core`）— agent 运行时：agent loop、LLM 调用、上下文管理（ActionChain 分支/Session）、能力（Ability）执行、per-agent 注入式装配。
- **Subject**（`ghrah-subject`）— agent 服务：工作区与沙箱、权限/HITL 审批、Project/Room/Task 管理、manifest store、事件持久化与恢复（reconcile）。运行时基于 [Ouroboros](https://pypi.org/project/cordis-ouroboros/) Unit 内核，**内嵌 Core 单进程运行**。
- **Protocol**（`ghrah-protocol`）— 跨进程协议：Envelope/CommandResult/Event 与各类 payload schema（Python 侧）；TS 侧 `@ghrah/protocol` 对齐演进。
- **Observer WebUI**（`ghrah-observer-webui`）— 前端与 CQRS 读取区，提供聊天、ActionChain 链视图、HITL 审批和 Project/Room 管理界面（Vue 3 + Vite）。通过 `/ws` 订阅 Subject 事件流，默认通过 `/api/v1/projects` 管理项目。

```
Observer WebUI (vite :5173) ──/ws、/api/v1──> ghrah-subject (:4112, 内嵌 CoreUnit)
                                              └── Subject 落盘：subject.db / ghrah.db / workspace
```

## 现状

- 版本 `0.2.0a0`（快速成型期，接口可能破坏性变更）
- Python ≥ 3.15.1 + [uv](https://docs.astral.sh/uv/)；Node.js ≥ 26 + pnpm ≥ 11
- 许可 Apache-2.0

模型连接通过 agentconf 0.4 模型端点解析；Agent 配置必须显式声明 `endpoint_name`。旧配置转换及正式依赖使用边界见 [模型端点与配置迁移](ghrah-core/docs/model-endpoints.md)。

Runtime `/v1` 管理契约与验证宿主**已退役**（M7，`872abfc`）；历史交付边界见
[Runtime 管理契约与验证链路交付说明（历史）](ghrah-subject/docs/runtime-management-contract.md)。

## 安装 v0.3.0 Linux x86_64 候选

从同一次成功的发行版验收运行下载 `release-toolchain`、`release-summary` 和整仓包 `release-full`。汇总清单记录 wheel、发布归档、运行描述和安装代的身份。可以用 [已验收批次 48369066572](https://github.com/ghrah-org/ghrah-monorepo/actions/runs/48369066572) 复现安装。 [工具链安装步骤](https://github.com/ghrah-org/ghrah-toolchain/tree/ci/t2-release#安装已验收的-v030-候选)

维护者可从默认分支的 [Distribution release verification](https://github.com/ghrah-org/ghrah-monorepo/actions/workflows/distribution-release.yml) 启动手动验收，填写支持 `build-full` 的 v0.3.0 产品候选及工具链候选的完整提交 SHA。工作流构建一份工具链 wheel 和一份整仓发行版。填入 `baseline_run` 时，首装、升级和回退均通过后才生成发布汇总。

## 快速开始

推荐借助九夏的工具链完成安装与部署，需要先安装uv:

1. 安装工具链并安装九夏
```sh
git clone https://github.com/ghrah-org/ghrah-toolchain
cd ghrah-toolchain
uv tool install . --editable
ghrah install https://github.com/ghrah-org/ghrah-monorepo
```

2. 启动九夏

```sh
ghrah start
```

3. 查看状态
```sh
ghrah status
```

启动后访问 `http://localhost:5173`（WebUI）。Ctrl+C 一键退出（进程组整组终止，退出时清理注入的 env 文件）。

只跑前端 demo（无需后端，协议级 mock）：

```sh
cd ghrah-observer-webui && pnpm dev -- --mock --scenario demo
```

## 仓库结构

根目录的 `ghrah.toml` 选择发行组件与 Subject 入口。各包的 `component.toml` 声明交付形式、构建依赖和验收探针。安装独立工具链后，可在本仓执行 `ghrah check` 或 `ghrah metadata --json` 做静态校验，再用 `ghrah build` 构建 `generic` 发行版。

| 目录 | 语言 | 说明 | 发布 |
| --- | --- | --- | --- |
| `ghrah-core/` | Python | agent 认知核心（loop/上下文/能力/装配） | PyPI `ghrah-core` |
| `ghrah-plugin/` | Python | 插件基础设施（plugin spec 契约/发现/注册/协商/离线验证） | 未发布（`publish.yml` 白名单未纳入） |
| `ghrah-protocol/` | Python | 协议类型与消息定义 | PyPI `ghrah-protocol` |
| `ghrah-subject/` | Python | 效果宿主（工作区/权限/HITL/Project/Room/恢复） | PyPI `ghrah-subject` |
| `ghrah-taskstore/` | Python | 任务归因内核（**可选组件**、首个接入插件系统的插件；tasks/claims/evidence 三表权威 + checker 扩展点宿主） | 未发布（`publish.yml` 白名单未纳入） |
| `ghrah-observer-webui/` | TypeScript | 观察端（`@ghrah/protocol`、`@ghrah/observer-core` 发 npm；`observer-web` 前端、`mock-server` 私有；`vscode-extension` 发 Marketplace） | npm / Marketplace |
| `scripts/` | Python | 发布、导出与迁移辅助脚本 | — |

## 测试与质量

```sh
uv run pytest ghrah-plugin ghrah-protocol ghrah-core ghrah-subject ghrah-taskstore  # Python 五包
uv run ruff check . && uv run ruff format --check .     # Python lint/format
pnpm build:deps                                          # TS 库包 dist（测试 / type-check 按 exports 消费 dist）
pnpm test && pnpm type-check                             # TS 测试 + 类型检查
pnpm lint                                                # TS lint（oxlint/eslint/stylelint/prettier）+ i18n/ui-token 门禁
```

发布前手工运行 GitHub Actions 的 `release-precheck`。它只测试、构建、审计并上传临时
artifact，不创建 tag、GitHub Release，也不向 registry 发布。

## 发布

各发布面使用独立版本和独立 tag：

- `py/ghrah-core@<PEP440>`、`py/ghrah-protocol@<PEP440>`、`py/ghrah-subject@<PEP440>` → PyPI；
- `npm/ghrah-protocol@<SemVer>`、`npm/ghrah-observer-core@<SemVer>` → npm；
- `vscode/ghrah-vscode-extension@<SemVer>` → VS Code Marketplace。

例如同一 alpha 代际在 Python 使用 `0.2.0a0`，在 npm/VSIX 使用 `0.2.0-alpha.0`。
`publish.yml` 会在上传前验证 tag 版本与目标包清单完全一致。GitHub Release 由独立的
`github-release` workflow 针对已经存在的展示 tag 显式创建。

本地完整预演（不会发布）：

```sh
uv run python scripts/release_dry_run.py --all --out-dir /tmp/ghrah-release
```

## 约定

开发/协作规范见 [AGENTS.md](./AGENTS.md)（工具链、代码规范、plans 目录约定）。

## LICENSE

Apache-2.0
