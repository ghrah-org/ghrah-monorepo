# ghrah v0.3.0 工作区

- [ghrah-kernel](ghrah-kernel/README.md) 提供微内核、服务监督者和结构化消息 SDK。
- [ghrah-init](ghrah-init/README.md) 提供系统启动和关闭入口。
- `ghrah-observer-backend/` 与 `ghrah-observer-web/` 提供运行期登记、同源 HTTP 入口和 Web 壳。
- `ghrah-counter/` 提供独立的计数 Provider 和前端构件。
- `ghrah-kernel-node/` 与 `ghrah-counter-node/` 提供 Node.js 接入层与计数后端。

## 开发与验收

- 使用 uv 和 Python 3.15.x。依赖锁在仓库根维护。
- 公开 Python 函数带类型标注与中文 docstring。测试使用 pytest，测试目录按被测模块组织。
- 生产 Python 文件的设计预算为 400 行，CI 上限为 600 行。测试文件的设计预算为 600 行，CI 上限为 800 行。按文件全部物理行计数。
- 领域数据、业务策略和 UI 归内核之外的组件。共享事实只有一个权威写者，其他副本由权威派生且可重建。
- 设计、任务和诊断文档维护在工作区的 `dev-docs/`。产品代码、代码注释和提交信息不引用计划文档的节点或阶段。
- 提交使用 Conventional Commits 和中文描述，例如 `fix(kernel): 修正服务收尾`。

```sh
uv sync --locked
uv run python ghrah-kernel/tools/check_file_lengths.py ghrah-kernel ghrah-init ghrah-observer-backend ghrah-counter
uv run ruff check ghrah-kernel ghrah-init ghrah-observer-backend ghrah-counter
uv run ruff format --check ghrah-kernel ghrah-init ghrah-observer-backend ghrah-counter
uv run pytest ghrah-kernel ghrah-init ghrah-observer-backend ghrah-counter -q -W error -o faulthandler_timeout=30
uv build --all-packages
pnpm install --frozen-lockfile
pnpm -r build
pnpm --filter @ghrah/kernel-node --filter @ghrah/counter-node test
pnpm --filter @ghrah/observer-web exec playwright test e2e/counter.spec.ts
```
