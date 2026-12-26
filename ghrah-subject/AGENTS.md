# ghrah-agent 开发约定

- 由 Agent 应用维护者负责。独立检出用于移交验收，权威仓切换前只在原仓登记工作树修订并重新导入，保持单一写入源。
- `src/ghrah_subject/` 保存应用实现，`services/` 维护服务、路由与工作进程声明，`web/` 维护严格 TypeScript 界面和宿主类型依赖。
- 交付包保持 `ghrah-subject` 与 `subject-project-web` 身份。修改服务声明时一起核对启动输入、消费契约和 Web 路由。禁止把用户数据库或本机配置带入归档。
- Python 使用 uv 和 Python 3.15，公开函数带类型与中文说明。生产文件上限 600 行，测试文件上限 800 行。Web 使用 Node 26 和 pnpm 12。文档和提交描述使用中文。
- 按 [README](README.md) 进行离线构建和安装代回读。单独运行 `pnpm --dir web install --offline --frozen-lockfile --ignore-scripts`、`pnpm --dir web run build` 和 `pnpm --dir web run test:unit` 检查界面。
- 在已安装对应 wheel、Observer 发布客户端、pytest 和 pytest-asyncio 的环境中，用 `python -I -m pytest -o asyncio_mode=auto tests/test_subject_launch.py tests/test_project_management.py -q` 检查启动和旧库。依赖系统组合、其他源码与样例的集成测试在原工作树复跑。
