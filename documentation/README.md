# ghrah 文档中心

本目录存放面向人的架构文档和模块级开发指导。临时调研、任务拆解与诊断材料仍放在 `dev-docs/`；套餐与构件的使用说明留在各自的 `README.md`。

## 目录约定

```text
documentation/
├── architecture/                 # 按发行版本归档的系统架构
│   └── v0.3.0/
│       └── ARCHITECTURE.html
└── development-guides/           # 模块级、跨版本维护的开发指导
    ├── agent-template-backend-implementation.md
    └── ghrah-core-architecture-design.html
```

- **`architecture/<version>/`**：描述指定发行版本的整体结构、装配、数据权威和运行链路。版本目录一经发布不再改写；新版本另建目录，例如 `v0.4.0/`。目录名使用产品版本号 `vX.Y.Z`。
- **`development-guides/`**：描述单个模块的边界、契约和施工方法。它们跟随模块演进更新，不按版本复制；新增指导时使用能识别模块和主题的稳定文件名，并在下方登记。

## 文档索引

### 架构基线

- [ghrah v0.3.0 系统架构](architecture/v0.3.0/ARCHITECTURE.html)：当前发行版的组件边界、授权与 Action、数据权威、对话与装配链路、运维与风险。

### 模块开发指导

- [Agent 模板创建后端实现梳理](development-guides/agent-template-backend-implementation.md)：模板创建从接口到入库的路径，以及备份 main 与当前实现的对照。
- [ghrah-core 分层架构设计与开发指导](development-guides/ghrah-core-architecture-design.html)：TOML 契约、Action 路由、DTO、门面、Service、VO 与统一 Entity 的边界和施工清单。
