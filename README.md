# ghrah v0.3.0

参伍以变，错综其数

v0.3.0 正在独立的推进实施，

当前提供 [ghrah-kernel](ghrah-kernel/README.md)、[ghrah-service-manager](ghrah-service-manager/README.md)，以及 Observer 和 Counter 运行示例。内核负责进程与访问机制，服务管理器负责引导、服务生命周期和整实例收尾。

使用 Python 3.15.x 和 uv，在仓库根目录执行：

```sh
uv sync --locked
uv run pytest ghrah-kernel ghrah-service-manager -q
uv build --all-packages
```

[空服务图启动说明](ghrah-service-manager/README.md)提供最小清单和运行命令。跨进程测试使用 Unix 本地 IPC。

## 从源码安装 ghrah 上游主发行版

`ghrah` 是上游主发行版，提供 Project、Project Room、Ability、Agentconf 和 Observer。首次启动后，可在实例设置里添加模型端点，再通过 Agent 模板创建 Project Agent。工具链从同一个 Git 提交构建这些组件，再将生成的发布目录安装为具名实例。安装工具链并将 `ghrah` 加入 `PATH`。如果 `uv python find 3.15` 找不到解释器，先运行 `uv python install 3.15`。构建还需要 Node.js 26 和 pnpm 12。从仓库根目录运行以下命令。 [工具链安装说明](https://github.com/ghrah-org/ghrah-toolchain)

```sh
ghrah build --repo . --ref commit:HEAD \
  --distribution-manifest examples/ghrah/distribution.toml --out ./dist/ghrah
ghrah distro install ghrah --release ./dist/ghrah
ghrah start ghrah
ghrah distro status ghrah --json
```

状态进入 `running` 后，打开 `http://127.0.0.1:4112`。该地址也会出现在 `data.addresses.observer`。Observer 沿用旧网关的端口，启动前请确保本机的 `4112` 可用。

主发行版默认使用启动用户的 `~/.agentconf/config.db`。实例设置、Project Agent 与 Core 的 MCP 解析共用这份配置库，已有模型端点可直接使用。

再次构建 `ghrah` 时可继续使用 `./dist/ghrah`，工具链会复用有效的组件缓存，并在校验通过后替换交付。重复安装相同产物会复用当前安装代。构建生成新产物时，先停止原实例，再将新产物安装到原实例名，以保留实例数据。

如果已安装为 `full` 实例且数据库版本匹配，可停机后运行 `ghrah distro update full --release ./dist/ghrah`，继续用 `ghrah start full` 启动原实例。`full` 在这里是本地实例名。

旧版主发行版的固定聊天记录仍保存在原实例数据根的 `agent-room/chat.sqlite3`。需要读取这份历史时，停机后切回原安装代，或将数据库副本放入独立 `agent-room` 实例数据根下的同一相对路径。

## Observer 与树外组件

Observer 后端接收运行期登记。打开实例地址的根路径 `/` 会直接显示已登记的界面。在同一地址后加上 `/desktop` 可进入多窗口桌面，主发行版的默认地址是 `http://127.0.0.1:4112/desktop`。桌面默认使用中文，可用 `/desktop?lang=en` 切换为英文。每个页面有独立的桌面，业务数据仍由同一套服务提供。

- 从底部 Dock 打开程序启动器，输入应用名或节点名后按回车。图钉可切换固定状态。运行中的应用始终出现在 Dock 上。
- 拖动标题栏移动窗口，拖动右下角调整尺寸，双击标题栏切换最大化。点击 Dock 上的前台应用可以最小化，再次点击可恢复。
- 关闭窗口后，应用继续保管当前视图。点右上角的应用程序托盘可以重新显示或确认退出。退出仅释放本桌面的应用实例，共享服务继续运行。
- 桌面设置可以切换背景、紧凑 Dock 和快捷方式。刷新页面或确认断线后新建桌面会重新开始，操作前请先保存编辑内容。
- 桌面设置和普通应用默认只显示一个内容区。需要多标签的 Web 根应用可以在 Observer 配置 `desktop_tabs` 中列出构件名，例如 `desktop_tabs = ["subject"]`。配置了标签借出或接纳的 Web 应用也使用标签窗口。
- 从 Dock 打开「文本编辑器」，点「打开文件」选择本机 UTF-8 文本（最多 8 MiB）。点击标签栏的「+」可以同时编辑多个文件。文件名旁的圆点表示尚未保存。
- 在编辑区使用 `Ctrl+O` 打开、`Ctrl+S` 保存、`Ctrl+Shift+S` 另存为，macOS 也可使用 `⌘` 代替 `Ctrl`。如果原文件已在其他程序中变化，请另存为新文件。浏览器不支持直接写回时，使用「下载副本」保留修改。

Observer 壳、Room 和输入框的 TypeScript 源码位于各自的 `src/`。运行 `pnpm -r typecheck` 可单独检查类型，`pnpm -r build` 也会检查类型，然后生成可由 Observer 直接发布的浏览器模块。构件通过 `@ghrah/observer-web/host` 引用宿主接口的类型。壳按 NodeTree 挂载构件，桌面在顶部显示连接状态。

```sh
uv sync --locked
pnpm install --frozen-lockfile
pnpm -r build
pnpm --filter @ghrah/observer-web exec playwright install chromium
pnpm --filter @ghrah/observer-web exec playwright test e2e/runtime.spec.ts e2e/desktop.spec.ts
```

双后端 Counter 是独立实验。共享工作区中的实验仓位于 `experiments/2026-12-01-external-counter-component/`，运行与验收命令见该仓的 `README.md`。

### Linux x86_64 原生桌面试装

已有本地试装包时，先核对发布者提供的校验值并确认回环端口 4112 空闲。在安装包目录运行以下命令，安装器会为当前用户注册「ghrah 桌面」并打开专用实例。加 `--install-only` 可以只安装。需要兼容的 GTK 和 WebKitGTK 4.1 环境，带 Arch 后备库的试装包在缺少系统 WebKitGTK 时还需要 Bubblewrap 与用户命名空间。

```sh
sha256sum -c ghrah-desktop.run.sha256
./ghrah-desktop.run
```

关窗后服务保持运行。再次打开会连接当前安装代。安装目录由安装器输出，运行其中的 `./ghrah-desktop --status` 查看状态，`./ghrah-desktop --stop` 停止专用实例及其任务。实例数据位于 `${XDG_DATA_HOME:-$HOME/.local/share}/ghrah-observer-desktop/state`。保留首装目录，实例环境会引用随包解释器。试装请使用隔离数据。

升级时请保存工作、关闭窗口、用旧目录里的 `./ghrah-desktop --stop` 停机，再运行新的 `.run`。安装器校验并切换发行版后更新菜单入口。程序按内容存放在不同目录，旧安装代仍依赖旧目录的解释器。重装相同发行版不会重复切换。

已有运行中的具名实例时，可单独构建宿主并连接。浏览器仍为默认目标。原生构建需要 Rust、C 编译器、pkg-config、GTK 3、WebKitGTK 4.1、libsoup 3 开发库和已缓存的 Cargo 锁定依赖。

```sh
uv run python scripts/export_desktop.py check --target tauri
uv run python scripts/export_desktop.py host --target tauri --out dist/host
dist/host/ghrah-observer-tauri --instance ghrah --ghrah "$(command -v ghrah)"
```

[导出脚本](scripts/export_desktop.py)的 `bundle --target tauri` 接受 `--host` 宿主目录、`--release` 由包管理器装配的 ghrah Schema 3 发行目录、`--tools` 含 toolchain.json、依赖锁及两份 wheel 的工具目录、`--wheels` 离线运行依赖目录、`--uv` 可执行文件和 `--out` 新目录。发布机用回执指定的 uv 与独立 CPython，并提前缓存工具链依赖。输出包含安装器、校验值和 `portable/`。使用后者时先运行 `./portable/ghrah-desktop --install`，之后运行 `./portable/ghrah-desktop`。其数据位置与菜单版相同。

### Windows x64 一键安装 ghrah

完整试装包 `ghrah-desktop-windows-x86_64.exe` 包含 Tauri 窗口、ghrah 主发行版、Python 3.15.2、uv、工具链和离线依赖。电脑需已有 WebView2 Runtime，回环端口 4112 须空闲。试装包尚未签名，请从可信来源获取并核对 SHA-256，先使用隔离数据。

用日常使用桌面的普通用户运行安装器，选择空目录。安装结束后打开「ghrah Desktop」，窗口会启动专用实例 `desktop`，核对服务后进入 `/desktop`。无需手工安装命令行工具。首次使用模型功能仍需配置自己的模型端点。静默安装用 `/S`，只安装，不创建快捷方式或开窗。

关闭窗口会保留后台服务。重新打开时连接当前安装代。要停机，先保存工作，关闭窗口，然后运行安装目录里的 `stop-ghrah.cmd`。停机后可运行 `Uninstall.exe` 卸载程序。实例数据保留在 `%LOCALAPPDATA%\ghrah-observer-desktop\state`。重新安装请使用原路径，现有实例会引用此处的解释器。

### 已安装桌面的独立更新（预览版）

已有 Linux x86_64 或 Windows x64 整包的用户可以使用独立启动器。原安装目录和 `state` 必须保留。启动器不改旧快捷方式。完成接管后，使用新入口的 `open` 命令启动，使用 `stop` 停机。旧快捷方式仍会打开旧宿主。

启动器、宿主和基础环境分别交付。请从可信发行记录单独核对启动器、两个 `part.json` 的 SHA-256 和目标运行计划。示例中的 `APP` 是原安装目录，`OLD` 和 `NEW` 是可信本地索引目录，`PLAN` 是目标 `runtime-plan.json`。在普通用户图形会话中执行。Windows 使用同目录下的 `desktop-update.cmd`，参数顺序与 Linux 一致。

```sh
./desktop-update "$APP" preview --host host "$HOST_SHA256" --base base "$BASE_SHA256" \
  --plan "$PLAN" --index "$OLD" --index "$NEW"
# 核对变更、磁盘空间、停机及回退条件，保存文档并关闭窗口后再执行
./desktop-update "$APP" apply --saved --operation desk-01 \
  --host host "$HOST_SHA256" --base base "$BASE_SHA256" \
  --plan "$PLAN" --index "$OLD" --index "$NEW"
./desktop-update "$APP" open
```

只升级宿主时仅传 `--host 目录 摘要`。原版宿主只能使用随包解释器，首次切换基础环境时须已有支持接管的宿主，或同时提供 `--host`。之后可单独指定 `--base 目录 摘要`。应用更新只需指定 `--plan` 和索引。可用原代的计划先接管，再单独升级应用。每次新操作使用新操作号。没有保存好文档时，停留在预览即可。

中断后执行 `./desktop-update "$APP" status` 查看 `pending` 和历史回执。确认窗口已关闭后执行 `./desktop-update "$APP" recover --saved --operation desk-01`。恢复会核对系统代，保留当前用户数据。工具链已经确认时补齐桌面确认。显示 `manual` 时请保留两代、原程序、快照和回执，先检查数据兼容性。不要卸载原解释器或删除 `slots`。详情见[工具包导出与兼容条件](ghrah-observer-tauri/README.md)。

### 尚未接管的桌面整包升级

Windows 用户请先保存工作、结束正在执行的任务并关闭桌面窗口。运行新版整包，选择**原安装目录**并确认升级。无需先卸载。安装器核对旧程序及候选发行版，正常停止专用实例的后台服务，再替换程序并更新实例。保留原有快捷方式。静默升级示例为 `ghrah-desktop-windows-x86_64.exe /S /D=C:\Apps\ghrah Desktop`，路径放在最后，成功返回 0，完成后需自行打开桌面。

两端均按组合包版本和修订号判断升级。相同安装代复用，拒绝降级和同一修订的不同内容。安装器沿用 `state/instances/desktop/distro.toml` 中的配置与数据根，工具链先创建候选环境并预检，切换前按配置拍取数据快照。默认数据位于实例的 `data/`，快照位于 `snapshots/`，默认保留最近三份。自定义数据根的快照存放在数据根同级的 `snapshots/` 下。配置 `snapshot_keep = 0` 会清空历史快照。升级前请另行备份重要数据、配置和外部工作区，预留运行环境和快照空间。

遇到错误请核对安装详情和实例日志。Windows 还可查看状态目录中的 `install-error.txt`。若有程序文件被改写、正在使用或路径过长，请先处理提示再重试。请勿删除实例目录。快照用于恢复数据，升级程序不会自动用快照覆盖当前数据。

### 为 Windows 生成整包

发布机需使用与服务管理器同步的 mei 和 ghrah-toolchain。通过[契约导出工具](ghrah-service-manager/tools/export_service_contract.py)校验两者，构建服务管理器 wheel 与工具链组并生成匹配的 `toolchain.json`。在原发行版所在平台，用该工具环境的 Python 执行以下命令。脚本只接收经验证的主发行版、纯 Python 组件和静态资源。

```sh
python -I ghrah-observer-tauri/packaging/prepare_release.py prepare --platform windows-x86_64 \
  --release "$RELEASE" --manager "$MANAGER_WHEEL" --observer-wheel "$OBSERVER_WHEEL" \
  --shell ghrah-observer-web/dist --out inputs
```

`OBSERVER_WHEEL` 指向由本次源码构建的 Observer 后端 wheel，Web 壳由 `pnpm --filter @ghrah/observer-web build` 生成。两者需一同提供。若原发行目录已包含相同修订的最新制品，可同时省略这两个选项。修改组件内容时须在打包配方中增加对应修订号。

把 `inputs` 目录、[Windows 运行时打包脚本](ghrah-observer-tauri/packaging/windows_runtime.py)、工具链组 `tools`、按工具依赖锁获取的 `tool-deps` 和按发行版依赖锁获取的 `wheels` 一起放在 Windows x64 发布机。轮子须兼容目标解释器。使用 uv 管理的 CPython 3.15.2 和已安装同一工具链组的发布环境。组合包修订号随发布批次分配。

```powershell
python -I inputs\prepare_release.py assemble --source inputs --out native --revision 7
python -I windows_runtime.py --release native\release --tools tools --tool-wheels tool-deps --wheels wheels --uv (Get-Command uv.exe).Source --out payload
```

核对脚本输出的 `runtime.zip` 摘要。在已配置 MinGW-w64、NSIS 和 Rust 目标 `x86_64-pc-windows-gnu` 的打包机生成 EXE。只向试装用户分发安装器和校验值。

```sh
uv run python scripts/export_desktop.py bundle --target tauri --platform windows-x86_64 \
  --runtime payload/runtime.zip --out dist/observer-de/ghrah/windows-x86_64
```

### Windows 和 macOS 独立桌面宿主试装

两份试装包只带窗口和内置启动页，不安装 ghrah 运行时。先核对交付的 SHA-256。打开后应显示「桌面宿主已就绪」、版本、系统和架构。可测试调整窗口大小、最小化、关闭和重开。当前试装包缺少发行商签名，系统可能阻止启动。

- Windows x64 需要 WebView2 Runtime。运行 `ghrah-observer-windows-x86_64.exe` 并选择空目录。交互安装会创建开始菜单入口，卸载时运行安装目录内的 `Uninstall.exe`。
- macOS 12 及以上的 Intel 和 Apple Silicon 设备共用 `ghrah-observer-macos-universal.zip`。解压后将 `ghrah Observer.app` 拖到「应用程序」。仅有临时签名，未经 Apple 公证。

已有本机实例时，可在「桌面」菜单选择「连接本机实例」。默认通过用户目录下的 `.local/bin/ghrah`（Windows 为 `ghrah.exe`）查询名为 `ghrah` 的运行中实例。也可用宿主可执行文件的 `--instance 实例名 --ghrah 工具链绝对路径` 参数指定实例。

发布机需预先缓存 Cargo 依赖并配置对应 Rust 目标和链接器。Windows 使用 MinGW-w64 和 NSIS。macOS 使用两种 Darwin 架构、macOS SDK、`lipo` 或 `llvm-lipo` 以及 `rcodesign`。导出目录必须尚不存在。

```sh
uv run python scripts/export_desktop.py client --target tauri --platform windows-x86_64 --out dist/observer-de/windows-x86_64
uv run python scripts/export_desktop.py client --target tauri --platform darwin-universal --out dist/observer-de/macos-universal
GHRAH_DESKTOP_CLIENTS="$PWD/dist/observer-de" uv run pytest -q ghrah-observer-tauri/tests/test_clients.py
```

## 启动固定 Agent 聊天

独立的 `agent-room` 示例在启动时装配单 Agent、Observer、Room、输入框和 Agentconf 配置客户端。首次启动后，可在 Room 顶部展开「模型配置」，新建提供商和页面所示名称的模型端点。端点名称默认为 `deepseek-v4.1-flash`，请求模型和提供商由用户选择。保存后即可发消息。需要改用其他端点名称时，在用于构建的源码提交中更新 `ghrah-subject/agent.toml`。

```toml
[model]
endpoint_name = "my-chat"
# agentconf_db_path = "/path/to/config.db"
```

配置只引用 Agentconf 端点，连接地址和密钥仍由 Agentconf 管理。从仓库根运行下面的命令。

```sh
ghrah build --repo . --ref commit:HEAD \
  --distribution-manifest examples/agent-room-v2/distribution.toml --out ./dist/agent-room
ghrah distro install agent-room --release ./dist/agent-room
ghrah start agent-room
```

在启动回执的 `services.observer.details.observer_url` 打开 Room，输入文本即可聊天。数据位于实例数据根的 `agent-room/chat.sqlite3`，重启后继续读取同一会话。用 `ghrah distro stop agent-room` 关闭系统。

示例清单把独立的 `room-composer` 挂在 Room 的 `composer` 插槽。用 `ghrah distro agent-room service stop room-composer` 停止 Composer，Room 仍可读取已有对话。用 `start` 重新启动 Composer。用 `enable` 或 `disable` 保存下次开机的选择。

## 启动 Project 管理

Subject 示例发行版以 Project 管理作为 Observer 根构件，可创建和归档项目，管理项目下的 Room，或关联已有本地目录作为 Workspace。

```sh
ghrah build --repo . --ref commit:HEAD \
  --distribution-manifest examples/subject-project-v2/distribution.toml --out ./dist/subject-project
ghrah distro install subject-project --release ./dist/subject-project
ghrah start subject-project
```

打开启动回执里的 `services.observer.details.observer_url`。有 Workspace 管理权限的操作者可直接关联服务端已有目录，填写绝对路径并避开受保护的数据位置。清单中的 `workspace_protected_roots` 可追加保护项。关联完成后，Agent 的读写范围由其显式授权决定。解除关联保留原目录。Project 管理记录保存在 有效数据根下的 `subject-project/project.sqlite3`，Workspace 挂载和 Agent 工作目录保存在各 Project 数据根中的 `.ghrah-workspaces.sqlite3`。

Project 的 Scheme 挂载点为 `/scheme/project/default`。其他构件可通过发行版配置挂入 Project 根节点的 `project` 插槽，通过 `@ghrah/subject-web/project-slot` 引用选中项目的参数类型。

## 启动 Project、实例设置与能力管理

完成相同的安装和前端构建后，启动包含 Ability 的发行版。

```sh
ghrah build --repo . --ref commit:HEAD \
  --distribution-manifest examples/subject-abilities-v2/distribution.toml --out ./dist/subject-abilities
ghrah distro install subject-abilities --release ./dist/subject-abilities
ghrah start subject-abilities
```

`subject` 发布 Project、Project Room 和项目输入框。在自定义清单中可用 `settings.subject.room_chat = true` 启用项目聊天，同时装配项目 Agent 并授予 Observer `room_chat_read` 和 `room_chat_send` 动作。升级现有清单时，沿用原有 `data_dir` 和 Project 数据根即可读回既有记录。

在 Project 左下角用头像或齿轮打开实例菜单。选择「能力管理」、「Agent 模板设置」或「模型与 MCP 管理」会打开实例设置，并定位到左栏的相应页面。同一区域显示 Observer 目录连接状态和实际地址，点地址可断开或重连。Core 面板提供来源筛选、搜索、分组和排序。展开包卡片及版本后，可查看工具、Skill、MCP 快照和文件校验，并为 Core 中已存在的 Agent 管理授权与工具名绑定。

在清单的 `settings.core-abilities.ability_install_root` 中指定安装目录，发行版示例将它投影到有效数据根下的 `abilities/`。在能力目录点「导入能力包」，可选择或拖入最大 256 MiB 的 ZIP。Core 校验归档、安装指定版本并刷新能力目录。同版本同摘要可重复导入，同版本内容不同会报冲突。安装后的定义位于 `<namespace>/<name>/<version>/ability.yaml`，记录位于同级的 `<version>.lock.yaml`。目录若由其他方式改动，可点「重新加载能力包」。

ZIP 支持已有 v1/v2 索引的源码包、裸 Skill、使用声明式 `Input` / `Output` 的 Python Operation 和 `origin: mcp` 声明。需要动态生成模型的 Operation 应随包提供构建好的 `ability.yaml`。导入阶段只读取 Python 源码。获得授权的 Operation 在实际调用时通过受信安装目录加载。MCP 声明通过 `mcp.server` 引用服务名称，Core 连接该服务读取工具并生成快照。

「Agent 模板」归当前 Subject 实例管理，可以在尚未选择 Project 时新建、编辑、查看历史修订和归档。模板存入 Subject 的 `project.sqlite3`，能力选择读取 Core 的实时目录。模板表单通过 Agentconf 客户端读取 LLM 端点，另有手动填写入口。自定义发行版中，`settings.subject.template_management = true` 启用模板 Web 路由。

Core 数据位于 有效数据根下的 `core-management/core.sqlite3`，包括能力版本摘要、授权和绑定。Subject 通过 `/scheme/ability/default` 读取当前可装配的能力候选，供 Agent 创建使用。该示例从空库启动时，Agent 下拉列表会显示「暂无 Agent」。

选中项目后打开「Agent 管理」，选择模板及修订。创建页自动采用该修订的能力和默认工具，可按需减少成员或修改已有的工具别名。创建完成后可修改展示和下次启动的模型配置，或启动和停止实例。实际启动使用该 Agent 的 Agentconf 模型端点。Subject 在该实例首次调用 Workspace 工具时固定可用的工作目录，停止时释放绑定。工具目录不可用时，Agent 仍可启动并处理轮次。

AgentManager 的详情集中展示当前状态、生命周期操作、能力授权和工具绑定。打开「Session 会话」并选择会话后，可查看轮次历史和 ActionChain 画布。画布按分支显示节点及父边，支持加载更早节点和打开详情。浏览选择独立于 Agent 当前执行的会话。

Agent 详情中的「Token 用量」可按最近 24 小时、最近 7 天或全部已记录时间查看，支持按 Room 会话筛选和按模型端点展开。输入、输出、缓存读取和缓存写入使用模型接口返回的计量。缓存是输入的拆分。统计涵盖启用记录后的模型回执，缺少计量的回执会单独计数。

### 实例目录与存储

在实例管理菜单打开「目录与存储」，查看本次启动使用的发行版清单、有效数据路径和来源，以及 Workspace 允许关联的目录根和受保护位置。配置来源会标明清单字段、兼容环境变量或默认值。Project 持久化根下的 Workspace 配置库以项目 ID 模板显示。Agent 的读写授权可在项目的 Agent 详情中查看。

该页面读取启动快照，修改清单或环境变量后需要重启。自定义发行版可以给 Observer 授予 `instance_storage_read` 来开放此页面的数据入口。

### 实例模型设置

从左下角的「模型与 MCP 管理」进入「模型」。在「提供商」保存基础地址和密钥，在「模型端点」选择提供商、接口格式及请求的模型。可以在「能力表」查看本地档案，也可以将档案绑定到端点并查看静态解析结果。模板和 Project Agent 从同一份目录取得 LLM 端点，本示例提供 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages 三种接口格式的候选。已运行的 Agent 会在下次启动时重新读取配置。端点改名后，需更新引用该名称的模板和 Agent。

`subject-abilities` 示例使用实例数据根下的 `agentconf.sqlite3`。未指定路径时，Agentconf 默认使用 `~/.agentconf/config.db`。已有 schema 6 配置可以继续使用。出现迁移提示时，通过独立 Agentconf 的 `migrate prepare` 与 `migrate apply` 命令处理。提供商详情显示脱敏的地址来源，编辑时将基础地址或密钥留空即可保留已有值，清空密钥使用单独的复选框。

自定义发行版若使用另一份配置库，可在 `settings.subject.agentconf_db_path` 配置绝对路径，也可以使用旧版 `GHRAH_SUBJECT_AGENTCONF_DB_PATH`。Init 会为 Agentconf Client、项目 Agent 工作者和 Core 投影该路径。本例为 Subject 配置了 `agentconf_catalog`，只授予它读取 LLM 端点名的权限。可用 `settings.subject.agentconf_api_formats` 按发行版的运行时能力限定候选格式。未装配 Agentconf 客户端的发行版仍可采用 `settings.subject.agentconf_db_path` 读取现有库的候选端点，或手动输入端点名称。

### 实例 MCP 设置

在同一设置入口切换到「MCP」，可保存独立的 MCP 提供商和服务。服务可使用无认证、随连接保存、共享认证或外部凭据。选择共享认证时，可继承提供商的默认绑定，也可为该服务单独配置绑定。提供商详情列出引用服务，删除前需要解除这些引用。

服务详情的「静态解析」显示连接来源与认证绑定。保存 Streamable HTTP 服务后，可在「能力管理」导入引用该服务名的 MCP 能力包，再按成员授予 Agent。服务、共享认证或凭据更新后，在「能力管理」点击「重新加载能力包」，或重启 Core，使新的配置修订生效。stdio、自定义传输和外部凭据支持保存和静态预览。协议版本提示随配置保存，Core 当前通过 MCP SDK 的初始化握手协商版本。

### Core 的能力管理与运行入口

使用 `ghrah-core/core-management.toml` 和命名服务即可管理 Agent 和能力。启用管理构件时设置 `publish_web = true`，并通过发行版的 `ready_dependencies` 为 Core Ability 声明 Observer 依赖。

普通宿主可直接打开 `/scheme/agent/default`。在发行版中向宿主授予所需动作，并在 `settings.core-abilities` 配置 `data_dir`。使用静态模型时还要配置 `model_url` 和 `model_name`。以下操作不需要启动 Subject。

1. 调用 `agent_create`，例如提交 `{"request_id":"one","name":"助手"}`。同一调用者重试原请求会得到原 `agent_id`。纯文本对话需要给 Agent 授予 `ghrah.core@0.1.0/conversation`。创建时附带能力需要 `ability_grant` 权限，指定默认工具别名还需要 `ability_bind`。
2. 调用 `agent_get` 读取配置版本和主分支。`agent_configure` 修改新分支的默认值，已有分支用 `agent_branch_configuration` 读取当前头，再用 `agent_branch_configure` 显式更新。
3. 调用 `agent_start`，传入 `agent_id`、新的 `instance_id` 和以 `config_revision` 为值的 `expected_revision`。Core 开始处理待办。停止时将同一对身份传给 `agent_stop`。

### 普通宿主怎样核对分支工具

创建方用 `agent_id` 和 `branch_id` 调用 `agent_branch_configuration`。查看 `tools` 中各工具的声明和执行器登记状态，用 `tool_resolution` 核对工具策略来源和模型端点限制。`tool_candidates` 还包括已授权但未绑定或暂时离线的候选工具。有待生效配置时，`pending_tools` 给出该配置对应的工具。

要核对上一轮向模型声明了什么，查看 `last_claim`。尚无领取记录时它为空。执行器下线或授权撤销会改变当前视图，已经记录的声明保持不变。实际调用结果请按下文的 `agent_history_turn` 查询。普通宿主仍通过 Ability 授权和绑定工具，不能用 `agent_branch_configure` 改写工具策略。

### 普通宿主怎样投递消息

给宿主授予 `message_send` 和 `message_get`，打开 `/scheme/message/default`。从 `agent_get` 取出自己的 Agent ID 和默认分支 ID，替换下例中的两个占位值，再调用 `message_send`。

```json
{
  "client_request_id": "morning-1",
  "targets": [{"agent_id": "<agent_id>", "branch_id": "<default_branch_id>"}],
  "blocks": [{"type": "text", "text": "整理今日待办"}]
}
```

默认发送请求，需要通知时加上 `"kind": "notification"`。也可用 `text` 代替 `blocks`。一次可提交 1 到 32 个不同的分支，所有目标一起受理。重复请求请保留原请求号、内容和目标顺序。Agent 可以在投递后再启动。

向 `message_get` 传入返回的 `message_id` 查询投递进度。单个目标尚未消费时，`turn_id` 为空，从 `delivery` 读取投递。消费后从 `turn` 读取归属，触发消息的回复在 `turn.reply` 中。批量投递时，再传一个 `deliveries` 中的 `delivery_id` 查看这条投递的正文和进度。只有原发送者可以读取这条消息。

已有轮次标识时，可直接调用 `message_get`，参数为 `{"turn_id":"<turn_id>"}`。这时不能同时传 `message_id` 或 `delivery_id`。结果只包含触发该轮的那次投递及其回复。补充消息仍按各自的消息或投递标识查询。Room 消息由所属项目查询。

`agent_branch_configuration` 和 `message_get` 的结果可能超过 64 KiB 的单帧上限。大结果需要运行环境启用共享映射，受管调用方也要协商结果传输。Python 宿主可用 `connect_worker(accept_shared_mapping=True, rpc_payload_directions=("result",))`。没有协商成功时，超出单帧预算的请求会报错。

### 普通宿主怎样核对一次执行

向宿主授予所需的只读动作，使用 `/scheme/agent/default` 查询自己创建的 Agent。先用 `agent_history_events` 传入 `agent_id`，保存返回的提交位置 `through`。翻页时把 `next_after` 作为 `after`，保持 `through` 不变。页末可能在一笔提交中间，不能用分页游标代替提交位置。

以下查询都传入相同的 `agent_id`、`branch_id` 和 `through`。

- `agent_history_state` 返回分支头与四项状态。传入 `node_id` 可读该分支历史上的指定节点。
- `agent_history_turn` 还需 `turn_id`，按实际消费列出消息、迭代、工具和等待进度。
- `agent_history_iteration` 还需 `turn_id` 和从零开始的 `iteration`，可以核对输入、当时的工具声明、每次尝试及结果。派生分支的 `clipped` 表示只能读取分叉前的部分。

若任一动作返回 `json_fragment`，保持原查询参数和返回的 `through`，将 `next_offset` 作为下一次的 `offset`。直到 `next_offset` 为空，再拼接片段并解析 JSON。

### 让受托服务登记能力并在 Core 管理宿主

发行版可为独立服务指定命名空间或完整包名。以下示例允许已装配的 `metrics` 服务在 Core 启动后提交 `lab` 下的定义。默认发行版未启用这个测试服务。

```toml
[settings.core-abilities.executors.metrics]
path = "/scheme/lab/metrics"
contract = "demo.metrics/v1"
delegation = { namespaces = ["lab"] }

[settings.metrics]
executor_target = "core-abilities"
```

服务需要绑定上述端点，提供生命周期动作 `publish_executor`。发行配置将 Core 的 `declare_ability`、`register_executor` 分别授权给服务，将服务的 `execute` 授权给 Core。服务收到发布通知后，依次调用 `/scheme/ability/default` 上的两个动作。

1. `declare_ability` 接收 `contract` 与 `definition`。后者是解析后的 v2 定义对象，按紧凑 JSON 编码最多 32 KiB。仅接受公开的原生外部 Operation。可以混合只读成员和声明了 `effects` 的成员。保留的 `agent:turn_completion`、旧 `require_hitl` 和申请成员的同名业务参数 `request_reason` 会使整包登记失败。操作路径仍按包内成员格式填写，Core 不加载该路径。返回包名、版本、定义摘要和变更标记。
2. `register_executor` 接收 `contract`、`refs` 和 `expected_revision`。首次从零发布完整的可用成员，Agent 仍需单独授权和绑定。服务或 Core 重启后先重新提交原定义，再发布可用成员。

若只核准单个包，可以使用 `delegation = { packages = ["lab.metrics"] }`。共享的 `ghrah` 命名空间只允许逐包核准，Core 内建包和 MCP 快照身份不可委派。定义内容、来源或契约有变更时需使用新版本。示例见[独立测试宿主](ghrah-service-manager/tests/metrics_host_fixture.py)。

在系统设置的 **Ability 配置** 中按宿主展开包组。宿主以 Core 接纳的服务主体为管理边界。一个 Subject 进程合并发布的操作显示在同一个服务下。内建能力和安装目录分别归入 CoreHost 和 PackageHost。

- 受托服务默认可用，副作用成员按包版本默认关闭。展开具体版本，核对成员和效果，选择「启用本版本副作用」，再按需授予 Agent。新版本须另行启用。停用宿主会同时阻止读写，保留已有许可和 Agent 绑定，不终止服务进程。
- 管理动作 `ability_host_configure` 只应授予受信管理端。参数包括目录返回的 `principal`、`contract`、布尔值 `enabled` 和 `effects_for`。后者为 `null` 时设置宿主开关，为 `{"package":"lab.metrics","version":"1.1.0"}` 时设置该版本的副作用许可。
- 发布有副作用的成员还要向 Core 开放 `plan`。宿主先无效果裁定，允许时可直接执行。拒绝时给出 `reason` 与 `requestable`。可申请时还需提供 `plan`，仅含 `plan_id`、目标 `target` 和影响 `impact`。只有 Agent 明确提供 `request_reason` 才会在可用的 Room 等待用户决定。批准仅针对这次调用，恢复时重新核对权限和计划。
- 启用副作用意味着信任组件正确声明效果并执行资源权限检查。宿主只应向有权处置该资源的 Room 开放申请。进程隔离和系统资源权限由部署方配置。

### Subject 项目与数据库

项目应用仍通过 Subject 的 `/scheme/project/default` 管理 Agent。Subject 保存项目归属、模板版本和显示名称，并通过 `/scheme/agent/default` 创建和配置 Agent。项目工作进程由 Init 启停。Core、Subject、服务管理器和发行清单需要配套使用。

v0.3.0 开发期间不迁移旧数据库。当前 Core 使用 v45，Subject 项目库使用 v14。同版本可以直接重启。遇到旧版本时，请为新实例使用空数据目录，原目录可以保留。

- 正式发行版在 `settings.core-abilities.executors.subject` 中核准 Subject 的执行端点、契约和包名，按 `artifact_root` 指向的制品读取定义。Subject 将各宿主的可用成员合并发布，默认包含 FS 和 Shell。Subject 在工具调用时准备目录并检查读写范围。Workspace 缺失或不可用时，已配置的工具仍出现在模型请求中，并在调用时返回 `TOOL_UNAVAILABLE`。纯文本及 Core 的 `session_info` 可继续执行。
- `settings.core-abilities.mcp_servers` 按安装快照中的服务器名称配置。每项设置 Streamable HTTP 的 `url`，可用 `bearer_env` 指定凭证所在的环境变量。
- `settings.core-abilities.agentconf_mcp = true` 启用 Agentconf MCP，只读打开配置库。也可通过 `agentconf_db_path` 指定路径并启用。显式声明在 `mcp_servers` 中的同名服务优先，其余按 Agentconf 服务名称查找。

### 从软件包生成发行版

使用 Python 3.15、uv、Node 26 和 pnpm 12，安装匹配的 `mei==0.1.0a2` 和 `ghrah-toolchain==0.3.0a1`。准备好离线依赖缓存，在本仓库根目录执行。`MINIMAL_REPO` 指向独立 ghrah-minimal-agent 仓库。以下命令在空目录打包，默认校验提交和工作副本。未提交的本地试验可给四次 `mei recipe build` 增加 `--development`，产物只供本机验收。

```sh
work=$(mktemp -d)
for recipe in subject-project extensions recipe; do
  mei recipe build "ghrah/$recipe.toml" --out "$work/$recipe"
done
mei recipe build "$MINIMAL_REPO" --out "$work/minimal"
python scripts/build_package_releases.py --out "$work/batch" --profile-revision 4 \
  --layout examples/kernel-only/packages.toml --layout examples/core-minimal/packages.toml \
  --layout examples/subject-project-v2/packages.toml --layout examples/agent-room-v2/packages.toml \
  --layout examples/ghrah/packages.toml --layout examples/subject-abilities-v2/packages.toml \
  "$work"/*/archives/*.ghpkg
```

`batch/index` 含全部被选中的成员和组合包。每个版本的装配声明位于对应示例目录的 `packages.toml`。发布新内容时须递增相关包及组合包修订号。历史清单命令只服务于尚未迁移的调用方。

离线复装验收会执行归档中的服务。只对已审核的本机产物操作，保持声明的端口可用。`PREVIOUS` 是已保存的旧交付目录集合，每个子目录含运行计划及原文件。验收使用批次内的全新根，已有验收目录会被拒绝。Linux 下为 Unix 套接字选择短临时目录。

```sh
python scripts/verify_package_releases.py "$work/batch"
python scripts/check_component_manifests.py --package-batch "$work/batch" \
  --previous-releases "$PREVIOUS" --observed "$work/batch/observed" --report "$work/comparison.json"
```

### 在没有 Subject 和 Observer 的环境中启动 Core

[最小发行版](examples/core-minimal/packages.toml)启用命名服务 `names`、管理宿主 `core-abilities` 和引导服务 `minimal-agent`。它与主发行版使用同一份 Core 服务定义，执行槽上限为 1。从包含这些改动的提交构建并安装到新实例。

```sh
ghrah distro install minimal --release "$work/batch/releases/core-minimal"
ghrah start minimal
ghrah distro status minimal --json
ghrah distro logs minimal
```

后台启动后，等待实例进入 `running`，在日志的 `ready` 事件中查看 `services.minimal-agent.details`。首次启动时，独立的 `ghrah-minimal-agent` 引导服务创建默认 Agent 并授予对话能力。重启后 `agent_id` 和默认 `branch_id` 保持不变。单独重启引导服务会复用运行中的 `agent_instance_id`，重启整个发行版后则产生新实例。用 `ghrah distro stop minimal` 停机。

新版使用实例数据根下的 `managed-core/` 和 `managed-abilities/`。旧单 Agent 入口的创建归属和外部发送者标识不同，请保留原有 `core/` 和 `abilities/`，不要直接把原数据库复制进新目录。

引导服务只负责创建、查询和启动，不提供聊天界面，也不自动发送测试消息。需要业务调用时，按上文的普通宿主示例为自己的服务授权，由它创建并管理自己的 Agent。分支使用 `agent_branch_create`，投递和回读使用 `message_send`、`message_get`。模型地址和名称由 `settings.core-abilities` 指定，启动成功不代表模型端点已可用。

### 普通宿主怎样处理无 Room 的 Ask

通过 `/scheme/message/default` 调用 `read_human_input`，传入 `agent_id`、`branch_id` 和 `turn_id` 读取最近的问题。在 `respond_human_input` 中传入相同地址、原 `request_id` 和 `answers`，传 `null` 表示取消。重复提交相同答复会返回原回执。两个动作需要分别授权。

创建服务可在得到相应动作许可后自行处理。要由独立服务代答，需在 Core 设置中明确代答范围。例如已登记的 `operator` 创建 Agent，`responder` 负责读取并答复，可在发行清单中加入以下配置。

```toml
[settings.core-abilities.human_input_responders]
operator = ["responder"]

[[access]]
subject = "responder"
resource = "core-abilities"
actions = ["read_human_input", "respond_human_input"]
reason = "为 operator 创建的 Agent 处理独立问答"
```

创建服务可从 `message_get` 的暂停回执中取得轮次地址，交给答复服务。管理宿主在已授权范围内同时具备读取和答复渠道时才会等待，否则工具返回 `HUMAN_INPUT_UNAVAILABLE`。服务重启后由创建方重新 `agent_start`，答复仍对应原请求。Room 问答和工具审批沿用各自的处理流程。

Python 使用 `from ghrah.legacy.core import open_core`，旧领域实现位于 `ghrah.legacy.agents`、`ghrah.legacy.communication`、`ghrah.legacy.ability`、`ghrah.legacy.mcp`、`ghrah.legacy.chat` 和 `ghrah.legacy.persistence`。`ghrah-core/src/ghrah/` 承载 `entity`、`ports`、`service`、`adapters`、`routing`、`bootstrap` 分层、兼容根模块与 `legacy/`；Core 不再提供顶层（非 `ghrah` 命名空间）导入路径。
