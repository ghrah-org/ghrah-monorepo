# 桌面宿主与基础环境的独立交付

外部启动器管理已有的 `desktop` 实例。首装仍由整包完成。接管、预览和出错后的命令见[使用说明](../README.md#已安装桌面的独立更新预览版)。

## 导出制品

在仓库根使用 Python 3.15.2 和 uv。下例导出 Linux 版本。Windows 在相同的锁定工作区使用 `--features windows-bundle --target x86_64-pc-windows-gnu` 编译，平台参数改成 `windows-x86_64`，原生输出目录为 `ghrah-observer-tauri/target/x86_64-pc-windows-gnu/release`。跨平台时务必使用目标平台的原生运行目录。

```sh
cargo build --release --locked --manifest-path ghrah-observer-tauri/Cargo.toml
platform=linux-x86_64
out=dist/desktop-update/$platform
uv run --no-sync python scripts/export_desktop.py update --target tauri --platform "$platform" \
  --part launcher --out "$out/launcher"
uv run --no-sync python scripts/export_desktop.py update --target tauri --platform "$platform" \
  --part host --host ghrah-observer-tauri/target/release --out "$out/host"
uv run --no-sync python scripts/export_desktop.py update --target tauri --platform "$platform" \
  --part base --runtime "$RUNTIME" --tools "$TOOLS" --out "$out/base"
```

`RUNTIME` 指向已核验的 Linux `portable` 或 Windows `runtime`。使用其中的 `bin/`、`python/`、`wheels/`，不带入原发行版的业务包。离线池需覆盖目标运行计划的所有第三方依赖。`TOOLS` 只放已核验的 ghrah-toolchain 和 mei 的两个通用 wheel。导出后保存两个 `part.json` 摘要。归档 Linux 制品时保留相对符号链接和可执行权限。发行方应独立发布可信摘要，不能只依赖同一下载目录内的校验文件。

## 兼容条件

| 对象 | 当前接口与限制 |
| --- | --- |
| 系统组合和 Web 资源 | 由工具链重放 ghrah 组合包。Observer 在已核实的回环地址提供 `/desktop`，编辑器按登记结果加载。运行计划和索引来自发行方 |
| 原生宿主 | `--host-info` 输出版本与接口。宿主版本从 0.3.0-alpha.2 起支持 `--managed`。Windows x64 需要 WebView2，Linux x86_64 需要 WebKitGTK 4.1 或原整包的兼容库及 bwrap |
| 文件能力 1 | 通过 `window.__GHRAH_EDITOR__` 和 `editor_open`、`editor_save`、`editor_release` 提供。窗口仅向当前授权页签发文档令牌，导航后失效。接口样本见 [Observer 测试](../ghrah-observer-web/tests/files.test.ts) |
| 基础环境 | 当前固定 CPython 3.15.2。原生解释器、uv、工具组和离线 wheel 池分别计算摘要，作为一个环境并排安装。候选版本为 ghrah-toolchain 0.3.0a6 和 mei 0.1.0a4，支持本地包更新 |
| 原有安装代 | 保留 Windows 虚拟环境引用的 `pyvenv.cfg` 路径和 Linux 解释器链接目标。新安装代用选中的基础环境创建。需保留原整包和引用中的槽位 |

外部启动器在 `state/desktop-update.json` 保存当前选择、未完成操作与历史。每条记录含宿主和环境身份、前后安装代、工具链预览及回执。接管过程中原安装目录保持原样。候选在同一文件系统的 `slots/` 中暂存、重新核验和发布。受控启动器和新整包共用安装锁。旧整包本身不了解接管记录，升级过程中请不要从原快捷方式另开窗口。

工具链以同一操作号管理快照、当前代与最后确认代。新宿主须通过本机 WebView 启动检查，在真实服务就绪后加载授权页面，随后才确认系统代和桌面记录。程序锁定、工具链拒绝恢复或无法确认停机时，保留操作现场。系统代一旦确认，重试恢复只补齐桌面确认。启动器不会覆盖业务数据库。

## 联合更新回归

运行 `cargo test --locked --manifest-path ghrah-observer-tauri/Cargo.toml` 和 `uv run --no-sync pytest ghrah-observer-tauri/tests -q`。在隔离的 Linux 图形会话中可设置 `GHRAH_DESKTOP_TRANSITION` 指向受信任的 JSON 文件。字段 `app`、`host`、`base`、`plan`、`old_index`、`index` 为绝对路径，`host_sha256` 和 `base_sha256` 是两份清单摘要。选择能验证数据兼容的两版组合，确保本机 4112 端口空闲。测试在临时用户目录安装，首次确认前中断进程，按原操作号恢复，再以新操作号完成升级。
