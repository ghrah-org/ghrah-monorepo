# 服务声明规范（Schema 2）

服务定义描述可由服务管理器启动、向内核登记至少一个动作的实现。它随一个软件包交付，文件为 `services/<id>.toml`。发行版可以多次选用同一定义，也可以只把它作为按需创建实例的模板。只有具体运行域收到内核登记回执，才能计为已登记服务。

## 包发行版中的服务来源

`packages.toml` 以 `package` 和 `definition` 从成员包选择 `services/<id>.toml`，入口引用同包的具名制品。服务依赖槽和运行计划内保留的 `component` 字段在这条路径上使用所属包的 ID。服务定义仍为 Schema 2，由服务管理器解析。装配输入先固定包身份、资源和投影，启动前再校验实际文件。纯资源包、仅供引导的 wheel 和管理端命令无需为此登记服务。

例如 `core-minimal` 使用 `ghrah-minimal-agent` 交付 `minimal-agent` 及其 Python 入口，并将 `core` 槽绑定到 `ghrah-core` 的 `core-abilities`。引导程序通过公开动作调用 Core。实例设置、授权和可写路径由发行版及实例管理，服务定义只声明使用条件。

## 名称和引用

普通 ID 完整匹配 `^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$`。适用于组件、制品、服务定义、角色、类别、Scheme、槽位、绑定、服务实例和模板。新定义按稳定职责命名，多角色可用 `<领域>-<角色>`，如 `subject-settings`。不要把版本、安装路径或运行域编号写入 ID。

| 名称 | 谁决定 | 如何使用 |
| --- | --- | --- |
| 旧组件 ID 和制品键 | 组件作者 | 发行版的 `component` 与 `definition` 选择本组件内的一个 `assets / ghrah-service` 文件。`definition` 在这里是制品键 |
| 服务定义 `id` | 服务作者 | 必须等于文件名去掉 `.toml`，在所属组件版本内唯一。跨组件查找须带上组件身份 |
| `provider` | 服务作者 | 入口识别实现角色的值。相同模块可以接收不同角色 |
| `service_kind` | 服务作者 | 受管启动记录的类别。多个角色可以同类，不能据此去重或授予权限 |
| `services.<实例>`、`templates.<模板>` | 发行版 | 两者共用名称空间，保留 `init`。实例名用于部署配置、绑定和管理状态。模板只能按需实例化 |
| 运行域、Scheme 引用和登记代次 | 运行时 | 标识本次运行和本次接纳。重启后须重新取得，稳定实例名不能替代这些凭据 |

例如 `subject-instance-settings` 和 `subject-settings` 的模块都是 `ghrah_subject.navigation_nodes`，类别都是 `instance-settings`，`provider` 分别是 `instance` 和 `settings`。合并这两个定义会丢失一个角色。反过来，一个定义被两个实例引用也无需复制源文件。

## 服务管理器负责解释的字段

Scheme 是向内核登记的一组命名动作及其契约。契约按非空、区分大小写的完整字符串匹配。动作名完整匹配 `^[a-z][a-z0-9_-]*$`，新动作建议用动词或动宾短语，多词用下划线。保留已有拼写和顺序。各动作数组非空且内部无重复。

| 字段 | 要求和边界 |
| --- | --- |
| `kind`、`schema`、`id`、`provider`、`service_kind` | 全部必填。前两项固定为 `"service"` 和整数 `2`。`description` 可选。组件版本由交付方维护 |
| `entry` | 必填。`artifact` 只能引用同组件制品。`loader` 指定加载器 ID、整数版本 `schema` 和按需提供的 `options` |
| `schemes.<名>` | 至少一项。每项必填 `contract`、`actions`，必须与实现的登记清单一致。生命周期契约为 `ghrah.service-lifecycle/v1`，同一生命周期动作在一个定义内只能声明一次 |
| `dependencies.<槽>` | 硬依赖，适用于必须先就绪或联动退场的目标。可为空表，或限定 `component`，再可选限定 `definition`。这里的 `definition` 指**定义 ID**。由发行版绑定实例 |
| `imports.<槽>` | 必填 `contract`、`actions`。`required` 默认真，要求有兼容绑定。`mount_setting` 可指定写入地址的配置指针。具备绑定不保证目标已经就绪 |
| `exports.<名>` | 指向本定义的 `scheme`，`actions` 必须为其子集。`resource` 默认 `/`。声明可供调用的范围，使用仍须装配授权与服务端核验 |
| `config` | `defaults_artifact`、`schema_artifact`、`file_artifact` 分别引用本组件的 `toml-defaults`、`json-schema`、`config-file`。通用约束随定义交付。部署地址和授权由发行版选择，用户数据留在实例目录 |
| `lifecycle`、`restart` | `start_timeout_ms` 为正整数，默认 30000 毫秒。重启默认 `never`，`on-failure` 可配 `delay_ms`、`max_attempts`、`reset_after_ms`。策略字段不会自动产生 `ready` 动作 |
| `observer.<特性>` | 提供 `module`、`node`，可列出 `slots`。有 `routes` 时须指定 `scheme`，可指定 `resource`。路由及上传步骤的动作须存在。要求生命周期动作 `publish_ui`。实际资源、挂载位置和目标由发行版选配 |

只有首三行的必填字段是所有定义共有的。其余表按需提供，拒绝未定义字段。服务不得内嵌构建任务、发行版实例表、开机集合、具体域或长期授权。

## 一份定义的装配示例

以下 `services/notes.toml` 对应 mei《组件声明规范》中的 `notebook`。组件交付 `wheel` 和 `notes` 两个制品。入口实现必须确实能处理 `read`。

```toml
kind = "service"
schema = 2
id = "notes"
provider = "notes"
service_kind = "notes"

[entry]
artifact = "wheel"
loader.id = "python-module"
loader.schema = 1
loader.options.module = "notebook.service"

[schemes.notes]
contract = "demo.notes/v1"
actions = ["read"]

[exports.read]
scheme = "notes"
actions = ["read"]
```

发行版在自己的清单中选择实例，以下仅为选用片段。

```toml
[services.work-notes]
component = "notebook"
definition = "notes"
```

即使制品键、定义 ID 和角色碰巧同名，也要逐层解析。实例 `work-notes` 可以有自己的配置和绑定。改动稳定名称须同步迁移引用、配置、授权和管理状态，验证回退。不可默默按同名重绑。

## 从声明到可用的判据

1. **定义有效**。检查文件身份、入口制品、Scheme、动作、槽位和引用。无 Scheme 或某项动作为空均拒绝。单独的资源目录、样式、命令行或引导 wheel 不产生服务，禁止为凑数添加空操作。
2. **装配有效**。工具链从固定制品和发行版选择生成运行计划。管理器应在启动前解析已核验的服务制品，将身份、角色、类别、入口、契约和动作与计划逐项对照，并按绑定和配置合并规则核对派生部分。缺失、漂移或不支持的入口应报出实例及字段并拒绝启动。不得回读开发目录覆盖安装代。
3. **登记成功**。启动实现，核对实际报告的 Scheme、契约、动作与选定定义。确认内核返回对应的 `scheme_handles`、`scheme_refs` 且引用属于当前域。仅有进程、计划、模板或开机记录不足以证明登记成功。
4. **服务可用**。按契约完成必要的 `ready`、命名换绑和相应发布确认。服务就绪、界面发布完成和调用获准分别核对。`publish_ui` 或 `ready` 是可实际调用的生命周期动作，即使没有业务导出也可成立。未启动模板不计入登记数。

## 离线规则与启动前校验

**加载器约束**。以下加载器均使用整数版本 1，选项位于 `entry.loader.options`，未知字段和版本会被拒绝。保留的内核注入参数不能写进 `args`。

| `entry.loader.id` | 制品与选项 |
| --- | --- |
| `python-module` | 引用 wheel，必填 `module` |
| `executable` | 引用原生可执行制品，可带固定 `args` |
| `node-script` | 引用单文件脚本，可带 `args` 和解释器版本范围 `version`。当前目标尚未锁定 Node，装配会失败 |

旧版 Schema 1 继续按原规则读取。迁移时保留 `entry.artifact`，将 `type` 改为 `loader.id`，添加 `loader.schema`，将 `module`、`args` 移入选项，`node_version` 改成选项 `version`。定义、动作、依赖和授权不随加载器迁移而改变。运行计划仍使用编译后的入口。

管理器维护[服务 Schema 2](../src/ghrah_service_manager/schemas/service-v2.json)与[离线读取器](../src/ghrah_service_manager/service_contract.py)。读取器只解析文件并检查引用，不导入内核，不执行构建、安装或入口。组件声明选择构建工具，服务声明只选择已交付的入口及其专用参数。原生程序、Python 模块与 Node 脚本共用角色、契约、依赖、配置和授权规则。能离线解析某类入口不代表当前发行版能装配它。

开发期可用 `mei check --service-manifest services/notes.toml`。mei 随包交付规则副本，工具链固定相同的版本及摘要。变更后，在本仓根目录使用当前管理器的开发环境，指定两仓的源码根目录。缺省只比对，更新副本时增加 `--write`。共享基础类型有差异时须先核对三类声明，导出命令不会覆盖此文件。

```sh
uv run --no-sync python ghrah-service-manager/tools/export_service_contract.py \
  --mei ../mei --toolchain ../ghrah-toolchain
```

运行时无需安装 mei。候选代预检和正常启动都先核对制品，再读取本代普通服务和模板的定义。入口与配置按所属组件的制品键解析。对照角色、类别、动作、策略、依赖槽、导入及发布时，保持发行版对实例、命名路径、部署设置和显式授权的选择。导入投影与自动授权按定义重新推导。Observer 发布描述必须唯一匹配一个特性。计划缺少证据或有歧义时拒绝启动。运行计划没有保存原始发行版的完整显式选择，仍需在交付时用发行版源码复算。

## 直接宿主与扩展的边界

服务可以在获准范围内向另一个服务开放扩展。接纳由直接宿主根据贡献方、契约、局部键、授权来源和本次代次决定。管理器协调双方的精确运行域与退出。旧域的迟到回执不得覆盖新代。挂载界面、发现资源或被接纳都不自动获得再授权或执行动作的权利。

若扩展本身显式开放下一层，下一层仍应按相同规则独立接纳。当前界面发布与执行器发布是两个具体场景。Schema 2 没有通用递归字段，不据目录层级创建子服务，不为静态资源生成运行域。

## 相关文档

- [服务管理器使用说明](../README.md)
- 组件交付字段见 mei 组件中的 `docs/component-manifest.md`。
- [Service Manager 独立交付和启动输入 v1](delivery.md)
