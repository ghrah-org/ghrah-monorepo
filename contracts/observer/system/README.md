# Observer 系统包

后端提供登记、同源 HTTP 和桌面会话。Web 壳提供桌面、普通页、Vue 运行时和默认主题。两包可以分别构建。运行时由发行版把壳与主题挂到后端，应用按[发布接口和宿主契约](../README.md)登记。

| 包 | 版本和修订 | 直接依赖 | 安装内容 |
| --- | --- | --- | --- |
| [ghrah-observer-backend](../../../ghrah-observer-backend/ghrah/recipe.toml) | 0.1.0-alpha.0 / 8 | ghrah-kernel 0.1.0-alpha.0，最低修订 4 | wheel 0.1.0a0、[服务声明](../../../ghrah-observer-backend/observer.toml) |
| [ghrah-observer](../../../ghrah/observer-web.toml) | 0.3.0-alpha.0 / 6 | ghrah-observer-backend 0.1.0-alpha.0，最低修订 8 | `shell` 导出四个文件，`style` 导出 theme.css 和 tokens.json |

## 从干净检出离线构建

在 Linux x86_64 使用 CPython 3.15.2、uv、mei 和 Bubblewrap。准备后端的[构建约束](../../../ghrah-observer-backend/uv-build-constraints.txt)对应的 uv 缓存，把已验收的 Kernel wheel 路径赋给 `KERNEL_WHEEL`，把[运行依赖锁](runtime-linux-x86_64.txt)对应的本地 wheel 目录赋给 `WHEELS`。构建 Web 壳时备好 Node 26、pnpm 12 和[独立锁](../../../ghrah-observer-web/pnpm-lock.yaml)对应的离线缓存。以下命令从源码仓根执行，输出目录必须尚未创建。

```sh
python3.15 -I -B contracts/observer/system/deliver.py \
  --kernel-wheel "$KERNEL_WHEEL" --wheelhouse "$WHEELS" --out dist/observer
(cd dist/observer && sha256sum -c SHA256SUMS)
```

加 `--only backend` 可省去 Node、pnpm 和 Web 源码。使用 `--only web --out dist/shell` 可省去 Kernel wheel、后端、uv 缓存和运行依赖目录。试构建须显式传入 `--development`。也可以只用 mei 执行其中一份配方。

```sh
mei recipe build ghrah-observer-backend --out dist/backend-build
mei recipe build ghrah/observer-web.toml --out dist/web-build
```

后端的输入都在自身目录。Web 配方位于壳与主题的共同上级，仅读取配方所列的两个子目录文件和 `tsconfig.web.json`。主题生成器只用 Node 内置模块。两者均无需根级依赖锁、共享 node_modules、应用源码或示例服务定义。旧组合配方仅提供旧服务定义时，后端构建钩子仍会校验并装入该定义。

交付脚本检查 mei 回读记录、文件表、依赖、导出和来源提交。在独立环境中用锁定的依赖安装 Kernel 和后端，验证发布接口与服务声明。交付目录含系统包、构建记录、`receipt.json` 和 `SHA256SUMS`。交付后端时另附 wheel、服务声明和运行依赖锁。同名 wheel 按系统包的修订及摘要识别。

## 用安装代联验

[空桌面清单](minimal.toml)只组合四包。用发行构建工具从本地归档生成测试批次，在新实例复装。再用装有 Playwright 和 Chromium 的 Web 工程核验。下例依赖原仓的组合脚本和锁，`TOOLS_PYTHON` 是已安装 mei 与 ghrah-toolchain 的解释器，`KERNEL_PACKAGE` 和 `MANAGER_PACKAGE` 分别指向 Kernel 修订 4 和管理器修订 6 的系统包。临时目录应使用短路径，以免超出 Unix 套接字长度上限。

```sh
export UV_OFFLINE=1 UV_NO_INDEX=1 UV_FIND_LINKS="$WHEELS"
"$TOOLS_PYTHON" scripts/build_package_releases.py --out dist/observer-test \
  --layout contracts/observer/system/minimal.toml --profile-revision 1 \
  "$KERNEL_PACKAGE" "$MANAGER_PACKAGE" dist/observer/*.ghpkg
"$TOOLS_PYTHON" scripts/verify_package_releases.py dist/observer-test
node ghrah-observer-web/check-installed.mts \
  dist/observer-test/instances/observer-minimal/current dist/observer/receipt.json
```

浏览器验收器仅用于可信测试批次，会启动安装代中的程序。它先比对两包摘要和八个安装文件，再核验页面、静态资源、目录、桌面设置与正常停机。换成完整 ghrah 测试安装代时还会检查旧应用和浏览器读写副本。两种组合都使用一次性数据目录。

| 组合 | 预期 |
| --- | --- |
| 空桌面与显式空应用表 | 目录为空，桌面设置无标签，编辑器入口不存在 |
| 主版按需选入 [text-editor](../../../text-editor/README.md) | 无包时没有入口，选入时仅显示一个入口。浏览器缺少原生文件接口时可以选取文件并下载副本 |
| 旧 Subject 与管理器修订 6 | 旧应用缺少启动声明，安装预检拒绝，须配套切换 |
| 最低宿主版本高于 1 或缺必需能力的应用 | 隐藏且不加载。仅缺可选能力的应用可以降级运行 |
| Web 壳修订 6 与后端修订 7 | 依赖求解拒绝 |
| 旧 Web 壳修订 4 与新后端 | 旧壳无法识别新应用清单。旧包只声明最低修订，发行锁需阻止这种混装 |

升级时配套选择两包。需要退回时同时恢复旧 Web 壳修订 5 与后端修订 7，同时移除独立应用投影，沿用实例数据和应用配置。系统包不包含实例数据、原生宿主或独立的编辑器包。
