# 文本编辑器

这是 Observer 的可选桌面应用。每个标签有自己的文档，支持打开 UTF-8 文件、原位保存、另存为和向借入的草稿引用选区。编辑器只接触宿主提供的文档和用户选定的文件。浏览器不支持写回时可以下载副本，下载不会清除未保存标记。

工具栏显示编码和换行格式。`CR/LF*` 表示原稿混用换行符。未修改时逐字保存，修改后统一沿用第一处换行。

## 独立构建

使用 Node 26 和 pnpm 12。在独立检出的仓库根运行以下命令。系统包使用 mei 和已填充的 pnpm 离线缓存。Linux 构建还需要 Bubblewrap。

```sh
pnpm install --frozen-lockfile --ignore-scripts
pnpm test:unit
pnpm build
mei recipe build . --target linux-x86_64 --out dist/package
```

[构建配方](ghrah/recipe.toml)只交付 [应用声明](application.json) 和编译后的 `editor.js`。宿主类型使用锁定的 0.2.0 归档。运行时从同源的 `/shell/vue.js` 获取 Vue。开发时修改源码后使用新的输出目录并加 `--development`。

## 接入桌面

需要 ghrah-observer 0.3.0-alpha.0 修订 6 或更新的同版修订，以及与之配套的后端。发行组合把 `text-editor` 加入成员，声明同名资源和投影，并将以下许可与现有 Observer 设置合并。

```toml
[resources.text-editor]
package = "text-editor"
export = "text-editor"
format = "web-assets"
members = ["application.json", "editor.js"]

[projections.observer.text-editor]
kind = "resource"
resource = "text-editor"
to = "/desktop_modules/text-editor"

[settings.observer]
desktop_tabs = ["text-editor"]
desktop_files = ["text-editor"]
desktop_borrow_hosts = ["text-editor"]
```

标签和文件能力都必须具备。接纳借入标签是可选能力，只有来源也获准借出时才能引用选区。移除时一并去掉成员、投影、资源和对应许可。切换前应先保存文档并正常退出。浏览器刷新会提醒用户推迟操作，强制终止进程可能丢失未保存的内容。

在测试机上使用 `node tests/check-installed.mts <安装代目录>` 对包含 Subject 的本地 ghrah 组合验收。脚本在临时目录启动服务，需要空闲的 Observer 端口、Linux Chromium 或 Windows Edge。它检查真实浏览器文件句柄，并用限定两个临时文件的替身验证原生桥接协议。原生对话框和授权实现由宿主单独测试。
