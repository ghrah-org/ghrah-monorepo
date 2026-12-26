# ghrah-agentconf-client

这个应用把模型提供商、模型端点和 MCP 连接接入 ghrah 的实例设置。模型目录可以单独使用。配置的持久化、兼容性检查和迁移由 Python 库 `agentconf` 负责。应用只通过 SDK 读写，拒绝自动迁移旧数据库。

| 制品 | 内容 | 使用条件 |
| --- | --- | --- |
| `ghrah-agentconf-client` | Python 服务、[服务声明](services/agentconf-client.toml)、Observer 发布客户端 wheel | 0.3.0-alpha.0 修订 4，安装依赖为 Kernel 0.1.0-alpha.0 最低修订 4 |
| `agentconf-settings-web` | 导出 `agentconf/connections.js`，在 `agentconf.connections` 登记 | 0.3.0-alpha.0 修订 4。组合将资源绑定到服务，提供 Observer 宿主、Vue 和路由授权 |

独立 Python wheel 的 `observer` 可选依赖只在受管登记时使用。桌面服务包随附一份原始客户端 wheel，组合无需另装系统包。同一安装代只能有一个成员提供该 Python 包。服务本身继续使用 `/scheme/agentconf/default` 和 `ghrah.agentconf/v1`，浏览器只进入获准的 `/browser` 动作。

## 离线构建

在 Linux x86_64 上准备 Python 3.15.2、uv、Node 26、pnpm 12、mei 和 Bubblewrap。将 `python3.15` 与 `mei` 加入 PATH。提前缓存 [Python 构建工具](uv-build-constraints.txt)、[测试依赖](tools/tests-linux-x86_64.txt)和 [Web 依赖](web/pnpm-lock.yaml)。在干净检出中任选一份配方运行，输出目录须尚未创建。

```sh
mei recipe build . --out dist/service
mei recipe build web --out dist/web
```

交付时将 `KERNEL` 和 `OBSERVER` 分别指向包含 [指定 SDK 归档](tools/inputs.json) 的目录，`WHEELS` 指向 [运行依赖](tools/runtime-linux-x86_64.txt) 对应的 wheel 目录。使用全新虚拟环境核对无界面导入，再加入发布客户端，从安装后的 wheel 运行测试。

```sh
python3.15 -I -B tools/deliver.py --kernel "$KERNEL" --observer "$OBSERVER" \
  --wheelhouse "$WHEELS" --out dist/release
(cd dist/release && sha256sum -c SHA256SUMS)
```

[交付程序](tools/deliver.py)记录来源、文件清单、归档摘要和原生依赖。用 `--development` 可试构建未提交的变更。试构建的回执不用于正式交付。

## 设置页升级验收

需要本地 Chromium 和四个已复装、使用默认模型库的可信主版安装代。安装代目录内应有 `runtime-plan.json` 和 `env/.venv`。依次选用旧版、仅替换设置页、再替换服务、同一应用与其他新版组件的组合。保持主版声明和平台锁一致，确保 Observer 端口可用。

```sh
pnpm --dir web install --offline --frozen-lockfile --ignore-scripts
pnpm --dir web run build
node web/tests/check-installed.mts "$OLD" "$WEB_ONLY" "$SERVICE" "$COMBINED"
```

[浏览器检查](web/tests/check-installed.mts)核对十个成员的归档摘要，在临时用户目录写入虚构的提供商、端点和 MCP 服务。它通过新设置页保存修改，最后回到旧版核对标识和修订。程序只输出组合信息及匿名记录标识，不使用真实模型服务。
