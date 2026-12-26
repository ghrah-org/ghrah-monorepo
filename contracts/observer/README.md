# Observer 应用接口

应用服务用 Python 客户端登记界面，Web 构件在编译时使用宿主类型。两者可分别交付。发行版使用[后端与 Web 壳两个系统包](system/README.md)提供运行中的 Observer。无界面组合可以省去这两份依赖。

| 制品 | 使用入口 | 最低接口与依赖 |
| --- | --- | --- |
| `ghrah-observer-client==0.1.0` | `from ghrah_observer_client import publish_ui` | `ghrah.observer.registry/v1` 受管登记，Python 3.15，`ghrah-kernel==0.1.0a0` |
| `@ghrah/observer-web@0.2.0` | `import type { ObserverHost } from "@ghrah/observer-web/host"` | `ObserverHostVersion = 1`，TypeScript 严格模式和 DOM 类型，样本锁定 TypeScript 5.9.3 |

## 构建和验收

在仓库根使用 uv、Node 26 和 pnpm 12。构建只读取接口源码、包清单、许可证和样本，输出目录须为空。加 `--only client` 或 `--only host` 可单独出包。

```sh
uv run --no-project --python 3.15.2 python contracts/observer/build.py dist/observer-sdk
```

把输出目录复制到任意工作区外的空目录，在副本中运行下列命令。将 `KERNEL_WHEEL` 设为已核验的 Kernel SDK wheel 绝对路径。首次安装需要能取得 cbor2 和 TypeScript。离线使用时应提前准备依赖缓存。

```sh
sha256sum -c SHA256SUMS
uv venv --python 3.15.2
uv pip install "$KERNEL_WHEEL" ./ghrah_observer_client-0.1.0-py3-none-any.whl
.venv/bin/python -I -B sample/check.py
pnpm --dir sample install --frozen-lockfile --ignore-scripts
pnpm --dir sample test
```

单项交付只运行对应命令。Python 样本核对两条导入路径和错误效果。Web 样本从本地归档编译 [最小构件](sample/demo.ts)，同时检查[不允许的调用](sample/limits.ts)。编译后的 `demo.js` 可通过环境变量 `OBSERVER_SAMPLE_JS` 指定绝对路径，在已构建 Web 壳和主题的源码仓运行 `pnpm --filter @ghrah/observer-web exec playwright test page-recovery`，用真实壳加载该文件。

## 登记和失败处理

[最小发布描述](sample/publication.json)中的 `configuration` 和 `arguments` 分别对应发行版核定的配置和服务管理器提供的目标域、代次。外层 `registry`、`host` 仅用于样本核验。发布者在启用 UI 后调用 `await publish_ui(caller, configuration, arguments)`，只请求 `register`。调用者不能借此更改获准发布的构件、路由或目录位置。

| 情形 | 返回或异常 | 效果 |
| --- | --- | --- |
| 首次登记 | `ProviderResult`，`registered=true, changed=true` | `EFFECT_OCCURRED` |
| 同一代重复登记 | `ProviderResult`，`registered=true, changed=false` | `NO_EFFECT` |
| 未选 UI 仍主动发布 | `ProviderFault("ACCESS_DENIED")` | `NO_EFFECT` |
| 发布参数缺失或代次无效 | `INVALID_ARGUMENT` | `NO_EFFECT` |
| 打开的 Observer 域已更换 | `PROVIDER_UNAVAILABLE` | `NO_EFFECT` |
| 已调用但缺少有效的受管回执 | `PROTOCOL_ERROR` | `UNKNOWN`，先核对状态再决定是否重试 |

Kernel 的远端拒绝、传输异常和取消沿调用链返回。已取得的句柄在退出时关闭，关闭时的远端错误或系统错误只写日志。旧调用方可继续从 `ghrah_observer_backend.publication` 导入。客户端只提供这一兼容子包，与完整后端安装在同一环境时不覆盖后端文件。卸载客户端后，后端自带的旧模块仍可使用。检查完整服务是否可用时，不能仅凭顶层命名空间存在作判断。

## 登记桌面应用

应用先用现有的 `register` 发布 Web 根构件。组合方把应用的 `ObserverApplication` 要求写入 Observer 配置的 `desktop_applications`，键为构件名。Observer 只接受已有资源目录的根构件。部署前可用[最小应用的配置样本](sample/publication.json)核对身份。示例中 `desktop_*` 是 Observer 的配置，`configuration` 和 `arguments` 是发布方输入，三者分开传递。

例如以下组合允许 `probe` 显示标签，未授权接纳其他应用的选区，因此仍可启动并只读预览。

```toml
[settings.observer]
desktop_tabs = ["probe"]

[settings.observer.desktop_applications.probe]
title = "示例预览"
minimumHost = 1
required = ["tabs"]
optional = ["quote"]
```

| 应用请求 | 组合方许可 | 使用方式 |
| --- | --- | --- |
| `tabs` | `desktop_tabs` | 根视图用 `host.setTabLabel?.(name)` 更新自己的标签。默认单内容窗口 |
| `offer` | `desktop_lenders` | 当前内容的接收端用 `host.offer` 登记，卸载或更换目标时调用返回的撤回函数 |
| `quote` | `desktop_borrow_hosts` | 用户借入内容后，根视图用 `host.quote?.(selectedText)` 只提交当前选区 |
| `textFiles` | `desktop_files` | 根视图用 `host.files` 打开、保存或释放用户授权的文档 |

新应用的借出与接纳均要求已获得 `tabs`。两端必须属于不同的实例。非当前标签或断线时无法写入草稿。归还、撤回或接收端替换后旧回调失效。标签授权不会自动带来文件权限。文件接口、标签命名和引用方法不向子插槽传递。允许借出的内容子树可由实际输入框登记接收端。

当前宿主接口版本为 1。超过该版本或缺少必需能力时，入口及其子树不进入桌面。可选能力不满足时只省去该能力。只有实际登记的发布身份才能启动，目录出现时不预加载脚本。撤回后窗口与本次挂载的授权一并失效，重新发布需重新启动。桌面专用入口不会出现在普通页。类型包只导出 `./host` 的声明，使用 Vue 的构件从 `/shell/vue.js` 共享运行时。

## 文件能力与降级

`textFiles` 表示支持用户选择的文本文件，不能据此假定有原位写入权限。应用应检查以下运行时结果。

- 缺少 `host.files` 时禁用对应操作并给出说明。可用时，`mode` 指示原生桥 `native`、浏览器选择器 `browser` 或下载副本 `download`。原生桥缺失时回到可用的浏览器方式。
- `inputOnly` 为真时用文件输入框获取 `File`，交给 `open(file)`。其他情况下使用 `open()`。文档只包含名称、原文和可尝试原位保存的标记。
- 用 `save(doc, raw, false)` 保存，另存时传 `true`。当 `copyOnly` 为真且文档没有写入句柄时，按钮应明确显示下载副本。取消或下载只返回 `undefined`，应用需保留未保存状态。成功后保管新文档并 `release` 旧对象。
- 只能交回同一挂载取得的原始文档对象。复制、跨标签或释放后再保存会被拒绝。挂载撤回会释放所有剩余令牌，迟到的打开结果也会释放。已发出的原生写入仍以宿主实际回执为准。

接口不会传递本机路径、原生令牌或浏览器句柄给构件。应用模块和壳仍在同一 JavaScript 环境执行，组合方须核验可信制品。此接口不隔离恶意同源脚本。

## 旧组合兼容

静态桌面应用由发行组合把 Web 资源目录投影到 `/desktop_modules/<组件名>`。该目录的 [application.json](../../text-editor/application.json) 声明组件名、单个 JavaScript 入口和应用要求。可选字段 `titleEn` 提供英文标题。后端只为明确选入的模块建立带文件摘要的同源地址。它没有服务路由，不接受服务接管，也不出现在普通页目录。无应用的组合仍能使用桌面设置。旧根构件沿用标签和借还许可。

桌面快照的 `applications` 按精确发布给出标题、标签和文件许可，借出、接纳仍由 `lenders` 和 `hosts` 列出。请配套切换后端与壳，旧快照中的 `editor` 入口已移除。
