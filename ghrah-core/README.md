# ghrah-core

Core 负责 Agent 执行、消息、能力目录和持久化。Python 导入路径保留 `ghrah` 命名空间。运行不要求桌面或项目管理应用。能力管理界面通过单独的系统包提供。

## 离线构建与安装验证

从干净的 Git 检出进入本目录。构建主机为 Linux x86_64，使用 CPython 3.15.2、uv、mei 和 Bubblewrap。将 `python3.15` 与 `mei` 加入 PATH。需要 Web 时另备 Node 26 和 pnpm 12。设置 `KERNEL_WHEEL` 为已验收的 Kernel 0.1.0a0 wheel 路径，`WHEELS` 为本地依赖目录。准备与 `uv-build-constraints.txt`、`tools/runtime-linux-x86_64.txt` 和 `tools/test-linux-x86_64.txt` 一致的本地 wheel 与离线缓存。Web 构建使用 `web/pnpm-lock.yaml` 锁定的离线依赖。

```sh
uv run --offline --no-project --python 3.15.2 python -I -B tools/deliver.py \
  --kernel-wheel "$KERNEL_WHEEL" --wheelhouse "$WHEELS" --out "$OUTPUT" --with-web
```

只构建运行包时去掉 `--with-web`。输出使用新的目录。开发快照需显式指定 `--development`。两份配方也可以分别调用 `mei recipe build .` 和 `mei recipe build web`，用各自的 `--out` 指定不同目录。

脚本核验 Kernel 摘要、wheel 元数据、能力定义与依赖。在空环境安装运行依赖与两个 wheel，检查无桌面导入，再安装测试依赖运行完整 Python 测试。通过后输出系统包、Core wheel、服务定义、Python 接口清单、样本、mei 记录与 `receipt.json`。回执记录源码提交、目标、程序包修订、数据版本和文件摘要。

## 应用接入

[Python 接口清单](src/ghrah/contracts/python-api-v1.json)列出了当前项目管理应用实际使用的模块和名称。列入清单的旧路径也在兼容范围内。[调用样本](src/ghrah/contracts/python-cases-v1.json)包含工具引用、参数校验、编码结果和错误码。两份文件随 wheel 安装，可通过 `importlib.resources.files("ghrah") / "contracts"` 读取。

在安装了 Core 的环境中执行以下只读检查。消费检查解析指定目录的静态导入，不加载应用源码。发行版检查由组合工程传入清单。

```sh
python -I tools/check_consumer.py "$AGENT_SOURCE"
python -I tools/check_distribution.py "$DISTRIBUTION"
```

当运行描述中的 `observer_publication` 缺失或为 null 时，Core 不加载 Observer。选择能力界面时，宿主在打开数据库前核验异步接口 `publish_ui(caller, configuration, arguments)`。过渡期间沿用 `ghrah_observer_backend.publication` 的公开入口。缺少客户端或签名不兼容时拒绝启动。发布仍由客户端核实目标域和登记回执。

Web 只使用 Observer 类型。本工程随附的过渡类型包来自源码提交 `4e101ec8`，可用 `python -I tools/host_archive.py "$SOURCE_REPO" "$TEMP_ARCHIVE"` 复建并与 `web/src/vendor/observer-host-v1.tgz` 比对。脚本只收录宿主类型、包说明与许可证。Vue 始终由宿主的 `/shell/vue.js` 提供。独立客户端和正式宿主类型包发布后需另行核对兼容性。

## 程序升级与数据

系统包 `ghrah-core` 0.3.0-alpha.0 修订 5 要求同一系列的 Kernel 0.1.0-alpha.0 修订至少为 4。可选包 `core-ability-web` 0.3.0-alpha.0 修订 3 提供 `ability.js`。能力服务定义为 [core-abilities.toml](core-abilities.toml)。

本次交付保持 `core.sqlite3` 数据版本 46。程序归档不带实例数据库、外部能力安装根或用户配置。升级沿用原有 `data_dir` 和 `ability_install_root`。切回旧组合前须确认其仍能读取当前数据，保留所有业务记录与授权。
