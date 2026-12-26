# Observer 应用接口

应用服务用 Python 客户端登记界面，Web 构件在编译时使用宿主类型。两者可分别交付。运行中的 Observer 仍由发行版提供。无界面组合可以省去这两份依赖。

| 制品 | 使用入口 | 最低接口与依赖 |
| --- | --- | --- |
| `ghrah-observer-client==0.1.0` | `from ghrah_observer_client import publish_ui` | `ghrah.observer.registry/v1` 受管登记，Python 3.15，`ghrah-kernel==0.1.0a0` |
| `@ghrah/observer-web@0.1.0` | `import type { ObserverHost } from "@ghrah/observer-web/host"` | `ObserverHostVersion = 1`，TypeScript 严格模式和 DOM 类型，样本锁定 TypeScript 5.9.3 |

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

## Web 接入边界

类型包仅导出 `./host` 的声明。需要 Vue 的构件从宿主的 `/shell/vue.js` 共用运行时。宿主版本是编译约定，运行时仍要逐次判断 `offer`、`quote` 和 `hosting`。缺少借用能力时，最小应用保留只读预览。v1 没有授予任意本机文件读写权限，也没有约定桌面应用的版本协商字段。
