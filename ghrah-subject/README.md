# ghrah-agent

ghrah-agent 提供项目、Room、工作区挂载、Agent 模板和受管 Agent 的应用服务及 Web 界面。仓库名称与安装身份分开。现有实例沿用 `ghrah_subject` 模块、服务 ID 和原数据目录。

## 离线构建

在 Linux x86_64 准备 Python 3.15.2、uv、Node 26、pnpm 12、mei 和 Bubblewrap。将 `python3.15` 与 `mei` 加入 PATH。预热 [Python 构建依赖](uv-build-constraints.txt)和 [Web 锁](web/pnpm-lock.yaml)对应的离线缓存。在本目录从干净检出运行以下命令，输出目录须尚未创建。

```sh
mei recipe build . --out dist/service
mei recipe build web --out dist/web
```

[服务配方](ghrah/recipe.toml)可单独运行，无需 Node。[Web 配方](web/ghrah/recipe.toml)可单独运行，无需安装服务。构建时用独立的宿主类型归档，共享运行中的 Observer 提供的 Vue。依赖目录和项目之间保留两级路径，避免 esbuild 写入的模块注释改变已有归档。

正式交付使用 [deliver.py](tools/deliver.py)。前四个参数是上游制品目录，内容和摘要见[输入清单](tools/inputs.json)。`WHEELS` 是[运行依赖锁](tools/runtime-linux-x86_64.txt)对应的本地 wheel 目录。Observer 参数指向发布客户端 0.1.0 和宿主类型 0.2.0 的联合交付目录。

```sh
python3.15 -I -B tools/deliver.py --kernel "$KERNEL" --manager "$MANAGER" \
  --core "$CORE" --observer "$OBSERVER_SDK" --wheelhouse "$WHEELS" --out dist/release
(cd dist/release && sha256sum -c SHA256SUMS)
```

试构建须显式使用 `--development`。交付脚本验证干净环境中的安装、七组旧输入、Core 公开 API、无界面导入和客户端登记。交付目录包含两个系统包、服务 wheel、Core 导入清单、运行锁、来源记录和校验清单。

## 包、服务与写入权

| 包或入口 | 版本或职责 | 依赖及边界 |
| --- | --- | --- |
| ghrah-subject | 0.3.0-alpha.0 修订 5，wheel 0.3.0a0 | 依赖 Core 0.3.0-alpha.0 最低修订 5、Kernel 0.1.0-alpha.0 最低修订 4。运行组合使用管理器修订 6 |
| subject-project-web | 0.3.0-alpha.0 修订 4，导出 `subject` | 七个 Web 文件继续使用既有归档。桌面组合配套使用 Observer 后端修订 7 和壳修订 5 |
| [subject](services/subject.toml) | 项目、Room 目录和成员、模板、Agent 关联、工作区挂载 | 独占 `project.sqlite3` 及各项目的 `.ghrah-workspaces.sqlite3`。Core 管理执行和消息事实，Init 管理运行意图 |
| [project-agent-runtime](services/project-agent-runtime.toml) | `ghrah_subject.agent_runtime.project_worker` | 由管理器启动的工作进程模板，使用组合显式提供的模型配置 |
| [subject-navigation](services/subject-navigation.toml)、[subject-instance-settings](services/subject-instance-settings.toml)、[subject-settings](services/subject-settings.toml)、[subject-agent-templates](services/subject-agent-templates.toml)、[subject-agent-manager](services/subject-agent-manager.toml) | 导航、实例、设置、模板和 Agent 管理页面 | 使用 `ghrah_subject.navigation_nodes` 登记。保留既有层级和路由授权 |
| [workspace-abilities](src/ghrah_subject/ability_packages/host.toml) | Workspace 文件系统和 Shell 的五份能力定义 | 由 Core 加载。实际可访问路径仍由项目挂载和逐项授权决定 |

## 配置与旧实例验收

只有 subject 通过[启动声明](launch-defaults-v1.toml)申请六个旧环境键。管理器传入已准入键及装配目录。应用解释数据库、项目根模板、托管 Workspace 根、能力安装根、模型库和日志级别。清单与环境指向不同值时拒绝启动。实例设置页只展示当前入口有依据的路径和保护范围。

自定义模型库需要在组合中显式提供给 Subject、项目工作进程、Core 和 Agentconf Client。参见[非默认模型库投影样本](tests/fixtures/model-projections.toml)。能力安装根也须给 Subject 和 Core 分别投影。只设置 Subject 环境变量不能改变其他服务的配置。

用可信的旧版和候选版测试安装代验收。两者均须包含 Observer、应用和管理器，且约定端口可用。使用新的输出目录，程序会创建匿名数据并顺序运行旧版、候选版、旧版。测试不会接管已有用户目录。

```sh
python3.15 -I -B tools/check_instance.py "$OLD_GENERATION" "$NEW_GENERATION" --out dist/replay
```

对采用模型投影样本的组合加 `--custom-agentconf`，另选输出目录。核对 `observed.json` 中的对象标识、目录、请求和表摘要。项目库版本保持 15。禁止两个服务同时写入同一数据根。程序回退须恢复配套管理器、应用与 Observer 组合并保留数据和配置。
