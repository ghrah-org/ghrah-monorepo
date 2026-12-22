# Agent 模板创建：备份 main 后端实现梳理

> 研究对象：`D:\codeWorkSpace\ghrah-project\备份\monorepo-main`，`HEAD = 6dcf57032fd6dd2a7be06f21a926066ae5cd939e`。本文是静态源码梳理，没有运行备份代码；链接与行号均以该备份为准。对比对象为当前 v0.3 工作区。
>
> 研究范围：模板创建接口 → 协议校验 → 应用服务 → 持久化编码／入库；同时交代表的数据实体、读回方式，以及模板如何被 Agent 实例创建消费、最终落到哪张表。

## 1. 先说结论

1. **备份 main 的模板设计已经是 member 维度，不是 ability 维度。** 新写入只有一张表 `agent_templates`，一行就是一个模板修订；成员存在独立的 `available_members` JSON 列，元素是带三段全名的成员引用，不存 ability 包请求。

2. **`agent_template_revisions.config` 是当前 v0.3 重写里的表，不是备份 main 的表。** 备份里这张旧表已在 schema v2 迁移时显式 `DROP`，源码注释写明 v1 从未发布；旧 `ability_request` 列也被改名为 `available_members`，只保留对旧数据的只读兼容。因此要改的是当前实现，目标数据形态可直接参考备份的 member 模型。

3. 备份把「模板」和「实例」拆成两个权威：**Subject 存模板申请，Core 存运行实例的完整定义快照**。模板只声明选了哪些成员；成员包的定义、权限路径、完整 axes 和运行配置是创建 Agent 时由 Subject 解析授权后交给 Core，Core 在启动成功后落 `agent_instances`。模板正文不直接进 `agent_instances`。

4. 备份模板的 `available_members` **不按包聚合**；每个元素是一个完整成员全名 `<namespace>.<name>.<member-key>`。包名由前两段派生，但落库保留扁平成员数组。成员是否存在、是否已授权等运行事实不在创建模板时确定。

5. 备份把「默认绑定哪些成员」放在**创建 Agent 时的渲染决策**，不存进模板：模板只列出 `available_members`，请求用 `initial_bindings` 指定创建时绑定集合，省略则全部可绑定成员绑定。模板存储要求成员全名唯一；需要「同一包只选一个版本」这类策略时，应在模板写入校验上表达，而不是塞进 `agent_template_revisions.config`。

## 2. 总体分层与权威

```text
HTTP POST /api/v1/agent-templates
  └─ AgentTemplateControlUnit._create                 Subject：观察端 HTTP
       └─ AgentTemplateCreateRequest.model_validate   Protocol：请求形状与 wire 视图
            └─ AgentTemplateService.create             Subject：补默认值、配置级校验
                 └─ TemplateStore.create               Subject：锁 + 事务 + 查重 + INSERT
                      └─ V1Format.to_columns           Subject：七组配置 → 七个 JSON 文本列
                           └─ subject SQLite：agent_templates

HTTP POST /api/v1/projects/{project_id}/agents
  └─ AgentCreateRequest.model_validate                Protocol：只传名称、模板 id/修订、期望状态、初始绑定
       └─ Projects.handle_command(project_add_agent)  Subject：事务锁内编排
            └─ prepare_agent_assembly                  Subject：模板 + 授权感知渲染 → 装配输入 v3
                 └─ Core create_agent_assembly         Core：按 spec 解析、启动、成功后写实例快照
                      └─ AgentInstanceStore.save       project SQLite：agent_instances
```

权威边界：

- Subject 的 `agent_templates` 是模板正文的唯一权威；模型、提示词、context policy、成员申请、权限申请、路径申请都在模板修订里。
- Core 的 `agent_instances` 是已创建实例运行配置的唯一权威；运行、恢复、启动一律读快照，不回读模板。
- Subject 的项目存储只保存 Agent 的组织记录（身份、展示字段、origin、期望状态），不保存第二份运行配置。

## 3. 模板创建接口：参数从外到内

### 3.1 HTTP 入口

文件：`ghrah-subject/src/ghrah/subject/units/agent_template_control.py`。

- 路由：`POST /api/v1/agent-templates`（`_create`，router 定义在第 236–341 行）。
- 鉴权：与 Ability 控制面共享回环授权逻辑；模板是 Subject 实例级资源，不在某个 Project 下。
- 请求体非 JSON／不是对象 → `invalid_request`。
- 用 `AgentTemplateCreateRequest.model_validate(body)` 校验；失败映射为 `invalid_request`（HTTP 400，创建请求不合法）。
- `payload = change.model_dump(mode="json", exclude_unset=True)`，交给服务。
- 成功返回 HTTP 201 与详情视图，`Location: /api/v1/agent-templates/{template_id}`。

**请求体没有** `template_id`、`revision`、`format`、`is_latest`、`reference_count`、`archived_at`、`created_at`。这些是服务端生成的存储事实。

### 3.2 请求参数总表

协议定义：`ghrah-protocol/src/ghrah/protocol/agent_control.py`。基类 `TreeModel` 是严格模型，拒绝额外字段。

| 顶层字段 | 必填 | 形状与默认值 | 说明 |
|---|---|---|---|
| `metadata` | 是 | 对象，见下表 | 模板身份与展示信息 |
| `model` | 否；显式 `null` 同缺省 | `{endpoint_name: string\|null, model_overrides: object\|null}` | 模型端点名，不是凭据；两者默认 `null` |
| `prompt` | 否；同上 | `{system_prompt: string}`，默认空串 | 系统提示词 |
| `context_policy` | 否；同上 | `{max_iterations, communication_timeout, window, overrides}` | 迭代、超时、上下文窗口覆盖 |
| `available_members` | 否；同上 | `AgentTemplateMemberView[]`，缺省为 `[]` | 可选成员引用；这是页面应展示和提交的维度 |
| `permission_request` | 否；同上 | `{auto_approve, require_approval_by_default, safe_extra_commands, safe_extra_sub_commands}` | 申请的工具审批策略 |
| `path_request` | 否；缺省 `[]` | `PathRequestView[]` | 申请的工作区路径权限 |

`metadata` 子字段：

| 字段 | 类型／默认 | 校验 |
|---|---|---|
| `namespace` | string，必填 | `^[a-z][a-z0-9_.]*[a-z0-9]$`；创建后不可改 |
| `name` | string，必填 | `^[a-z][a-z0-9_]*$`；创建后不可改 |
| `title` | string，默认 `""` | 展示名 |
| `description` | string，默认 `""` | 简介 |
| `tags` | string[]，默认 `[]` | 协议层仅拒绝空白元素；持久化规范化去重排序 |
| `icon` | string，默认 `""` | 图标标识 |
| `deprecated` | bool，默认 `false` | 弃用标记 |

`available_members[]` 是重点：

| 字段 | 类型／默认 | 规则 |
|---|---|---|
| `namespace` | string，必填 | 所属包命名空间 |
| `name` | string，必填 | 包名第二段 |
| `member` | string，必填 | 必须是三段全名，且前两段等于 `namespace`、`name` |
| `type` | `operation` / `skill` / `mcp`，默认 `operation` | 成员种类；MCP 在协议上单独标 `mcp` |
| `version` | string 或 `null`，默认 `null` | `kernel` 成员必须为 `null`；`external` 若给定不能是空白 |
| `ability_type` | `kernel` / `external`，默认 `external` | 成员定义来自内核还是外部 Ability 包 |

`permission_request` 的默认轴：`auto_approve=[]`、`require_approval_by_default=true`、`safe_extra_commands=[]`、`safe_extra_sub_commands=null`。协议层把最后一项的列表元素在内存中转为 tuple；落库时仍序列化成 JSON 数组。

`path_request[]` 每项字段：`scope`（`agent` / `package`）、`package`（可空；`scope=package` 时必填，`agent` 时必须为空）、`workspace_role`（非空）、`subpath`（非空，禁止绝对路径、盘符、`..`）、`access`（`read` / `write`）、`deny`（bool）。它声明的是申请，不是已生效授权。

`context_policy` 默认：`max_iterations=-1`（≥ -1）、`communication_timeout=300.0`（≥ -1）、`window=null`、`overrides=null`。`window` 原样保留为对象/null；`overrides` 可包含 `current_time_at`（仅 `user_turn_start` 或 null）、`include_turn_number`（默认 false）、`persistence{type,compress,auto_persist 均可空}`。

### 3.3 协议校验 ≠ 落库规范化

Protocol 的 `AgentTemplate*View` 是传输契约，负责字段形状、字面量、基础范围；`template_store/models.py` 的 `AgentTemplate*` 是持久化契约，在 `service.create` 里再次校验并规范化：

- `tags`：Protocol 只查非空白；持久化层做 `sorted(set(tags))`。
- `available_members`：Protocol 不排序不去重；持久化层要求 `member` 唯一并按全名排序。
- `path_request`：持久化层按 `(scope, package or "", workspace_role, subpath, access)` 排序；同 `(scope, package, workspace_role, subpath)` 的重复声明直接拒绝（即使 access 不同）。
- 持久化模型 `extra="forbid"`、`frozen=True`；错误最终由 `_guarded` 转成稳定业务错误码或 400，不把 Pydantic 堆栈返给调用方。

所以「入口参数」和「入库结构」字段相近，但不是原样照抄：入口允许顺序/重复由持久化层规范，默认值由两层各自补齐。

## 4. 应用服务如何构造配置

文件：`ghrah-subject/src/ghrah/subject/template_store/service.py`。

```python
_REPLACE_GROUPS = (
    "model", "prompt", "context_policy",
    "available_members", "permission_request", "path_request",
)

async def create(self, payload: dict[str, Any]):
    source = {"metadata": payload.get("metadata")}
    defaults = {"available_members": list, "path_request": list, ...}  # 非列表组默认 {}
    for group in _REPLACE_GROUPS:
        source[group] = payload.get(group) or defaults[group]()
    config = AgentTemplateConfig.model_validate(source)
    return await self.store.create(config)
```

要点：

1. `metadata` 必须来自入口，缺失即校验失败；其他组缺失或显式 `null` 都回到默认值。
2. `model/prompt/context_policy/permission_request` 即使不传，也由 `AgentTemplateConfig` 填全默认子字段后参与落库，不会缺席 JSON 列。
3. `AgentTemplateConfig.document()` 只是 `model_dump(mode="json")` 的七组内存文档；没有 `surface`。模型里虽有 `AgentTemplateSurface`，但当前配置模型未挂载它，不能凭类存在就认为模板会保存 surface。
4. 旧 `AgentTemplateAbilityRequest` 带 `before` 校验器：若输入没有 `available_members`，会把旧 `packages/members` 展开成新成员数组；它用于旧记录读兼容，新创建不应产生旧对象形态。旧字段 `whole_container` 在新写入里没有语义，落库时拒绝。

## 5. 数据层：实体、编码、DDL 与索引

### 5.1 表的数据实体

`ghrah-subject/src/ghrah/subject/template_store/models.py` 中的 `AgentTemplateRecord` 是一行数据的完整实体：

| 列／实体字段 | 类型 | 来源与含义 |
|---|---|---|
| `template_id` | string | 新模板 `uuid4().hex`；同一模板所有修订共享 |
| `revision` | int ≥ 1 | 新建恒为 1；更新 +1 |
| `is_latest` | 0 / 1 | 新建 1；同模板出新修订时旧行置 0 |
| `format` | string | 恒 `ghrah.agent-templates.v1`；决定七列如何解析；调用方不可指定 |
| `metadata` | JSON 文本对象 | 身份、标题、描述、标签、图标、弃用标记 |
| `model` | JSON 文本对象 | `endpoint_name`、`model_overrides` |
| `prompt` | JSON 文本对象 | `system_prompt` |
| `context_policy` | JSON 文本对象 | 迭代/超时/窗口/覆盖项 |
| `available_members` | JSON 文本数组 | 每个元素是一个全名成员引用；**不是包授权表，也不是 ability 请求** |
| `permission_request` | JSON 文本对象 | 审批/安全命令策略 |
| `path_request` | JSON 文本数组 | 路径读写申请及 deny 规则 |
| `reference_count` | int ≥ 0 | 被 Agent 实例引用的次数；新修订从 0 开始 |
| `created_at` | RFC3339 UTC 文本 | 创建时间，秒精度 `...Z` |
| `updated_at` | RFC3339 UTC 文本 | 最近更新时间 |
| `archived_at` | 文本或 null | 归档时间；归档按 template_id 作用于全部修订 |

另有一个记账表 `subject_schema_versions(component TEXT PRIMARY KEY, version INTEGER NOT NULL)`，记录 `agent_template_store` 的 schema 版本，当前为 2。它不是业务实体表，但属于数据层落地事实。

### 5.2 `agent_templates` DDL 等价结构

```sql
CREATE TABLE agent_templates (
    template_id       TEXT    NOT NULL,
    revision          INTEGER NOT NULL,
    is_latest         INTEGER NOT NULL DEFAULT 1,
    format            TEXT    NOT NULL,
    metadata          TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    prompt            TEXT    NOT NULL,
    context_policy    TEXT    NOT NULL,
    available_members TEXT    NOT NULL,
    permission_request TEXT   NOT NULL,
    path_request      TEXT    NOT NULL,
    reference_count   INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL,
    archived_at       TEXT,
    PRIMARY KEY (template_id, revision),
    CHECK (is_latest IN (0, 1)),
    CHECK (revision >= 1),
    CHECK (reference_count >= 0)
);
CREATE UNIQUE INDEX uq_agent_templates_latest
    ON agent_templates(template_id) WHERE is_latest = 1;
CREATE INDEX idx_agent_templates_template ON agent_templates(template_id);
CREATE INDEX idx_agent_templates_archived ON agent_templates(archived_at);
```

（DDL 等价于 `template_store/store.py` 的 `_SCHEMA`；这里只调整排版。旧表 `agent_template_revisions`、旧列 `ability_request` 在新 schema 里都不存在。）

实体关系非常薄：**没有** `agent_template_members` 关联表、`template_abilities` 表，也没有外键指向能力目录；一个模板是 `agent_templates` 里的若干行，一行承载该修订的全部配置。成员只是 `available_members` JSON 数组的值对象，不是独立实体。

### 5.3 七个 JSON 列的编码规则

文件：`ghrah-subject/src/ghrah/subject/template_store/formats/v1.py`。

- `metadata`、`model`、`prompt`、`context_policy`、`permission_request`：对各自持久化模型的 `model_dump(mode=json)` 结果做 `json.dumps`。
- `available_members`、`path_request`：先对数组每项 `model_dump(mode=json)`，再对列表 `json.dumps`。
- 统一 `sort_keys=True, separators=(",", ":"), ensure_ascii=False`：对象键字母序、无多余空格、中文原字符存储。
- 字段缺省不落成缺列：每列都是完整自描述 JSON；`format` 决定解析策略。`resolve(format)` 查注册表，未知格式显式失败，不猜测回退。

以「演示用」输入为例（以下成员/端点是为解释结构编造的值）：

```json
{
  "metadata": {"namespace": "demo", "name": "assistant", "title": "演示助手", "tags": ["ops", "demo", "ops"]},
  "model": {"endpoint_name": "local-main"},
  "prompt": {"system_prompt": "你是一个严谨的助手。"},
  "available_members": [
    {"namespace": "demo", "name": "search", "member": "demo.search.query", "type": "operation", "version": "1.2.0", "ability_type": "external"},
    {"namespace": "ghrah", "name": "guide", "member": "ghrah.guide.writing", "type": "skill", "version": "0.1.0", "ability_type": "external"},
    {"namespace": "ghrah", "name": "core", "member": "ghrah.core.branch_info", "type": "operation", "version": null, "ability_type": "kernel"}
  ],
  "permission_request": {"auto_approve": [], "require_approval_by_default": true, "safe_extra_commands": [], "safe_extra_sub_commands": [["git", ["status", "diff"]]]},
  "path_request": [{"scope": "agent", "package": null, "workspace_role": "primary", "subpath": "src", "access": "read", "deny": false}]
}
```

经 `TemplateStore.create` 规范化后的关键行值（只列变化的列，`created_at/updated_at` 用 T 代替具体时间）：

| 列 | 落库文本／值 |
|---|---|
| `template_id` | 新 uuid4 hex，例如 `a1b2...` |
| `revision` / `is_latest` / `reference_count` | `1` / `1` / `0` |
| `format` | `"ghrah.agent-templates.v1"` |
| `metadata` | `{"deprecated":false,"description":"","icon":"","name":"assistant","namespace":"demo","tags":["demo","ops"],"title":"演示助手"}` |
| `model` | `{"endpoint_name":"local-main","model_overrides":null}` |
| `prompt` | `{"system_prompt":"你是一个严谨的助手。"}` |
| `context_policy` | `{"communication_timeout":300.0,"max_iterations":-1,"overrides":null,"window":null}` |
| `available_members` | 长度为 3 的数组；保持数组，不按包合并。排序按 `member` 字符串：`demo.search.query`、`ghrah.core.branch_info`、`ghrah.guide.writing`。每项键序为 `ability_type,member,name,namespace,type,version`。例如 kernel 项 `{"ability_type":"kernel","member":"ghrah.core.branch_info","name":"core","namespace":"ghrah","type":"operation","version":null}` |
| `permission_request` | `{"auto_approve":[],"require_approval_by_default":true,"safe_extra_commands":[],"safe_extra_sub_commands":[["git",["status","diff"]]]}` |
| `path_request` | `[{"access":"read","deny":false,"package":null,"scope":"agent","subpath":"src","workspace_role":"primary"}]` |
| `archived_at` | `null` |

注意：`available_members` 每个对象没有 `package` 字段，包由 `namespace + "." + name` 派生；也没有配置好的权限路径或 `axes`，那是实例快照层的事实。

### 5.4 新建事务

`TemplateStore.create(config)`（`store.py`）：

1. 取得 store 的异步写锁。
2. 生成 `template_id`、RFC3339 时间，`_new_row` 填修订 1、`is_latest=1`、`reference_count=0`、固定 `format`，再取 `resolve(format).to_columns(config)`。
3. `BEGIN IMMEDIATE`。
4. 以 `json_extract(metadata, '$.namespace')`、`json_extract(metadata, '$.name')` 对所有修订查身份是否已存在；存在抛 `TemplateIdentityConflictError`。
5. `INSERT` 全列，`COMMIT`；任何异常回滚。
6. 重新按 `(template_id, 1)` 读回，转成 `AgentTemplateRecord` 返回给服务/接口；HTTP 201 详情是再映射到 `AgentTemplateDetailView`。

持久化异常到 HTTP：`ValidationError → invalid_request 400`；`TemplateIdentityConflictError → template_identity_exists 409`；`TemplateNotFoundError → template_not_found 404`；`TemplateConflictError → template_revision_conflict 409`（必要时附当前修订号/归档标记）。

## 6. 更新、归档与读回

同一个实体采用「同模板多行、旧行降 is_latest」：不是原地改旧修订。

- `update`：先 `store.get(template_id)` 取最新；不存在/已归档/CAS 不符分别报错。从旧 config.document 出发，`metadata` 只能改 `title/description/tags/icon/deprecated`（`namespace/name` 身份不可变）；其余六组在请求出现且非 null 时整组替换，缺省/null 保留旧值（与创建补默认不同）。再次 `AgentTemplateConfig.model_validate`。事务内先 `UPDATE` 旧最新行 `is_latest=0, updated_at=now`，再 `INSERT` 修订 +1 的新行，`format` 沿用旧行，`reference_count=0`；旧修订配置与引用计数保持供历史实例读取。
- `archive/unarchive`：按 `template_id` 更新所有修订的 `archived_at`；归档模板不能出装配。引用计数按具体修订单调维护：创建 Agent 成功后 `increment_reference(template_id, revision)`；删除 Agent 对应 `decrement_reference`，下界保护。
- `get` 默认取最新行；`get_version(template_id, revision)` 取指定修订；`versions` 升序列出历史。`_row_to_record` 先 `resolve(row["format"])`，再 `from_columns` 解码七列，经持久化模型验证还原 `AgentTemplateConfig`。新增 format 是注册新解析策略，不是给这个表加列。
- 列表查询默认 `is_latest=1 AND archived_at IS NULL`，可按 metadata 的 namespace/name/deprecated 过滤，tags 在 Python 层过滤。Summary 视图不含完整配置；Detail/Revision 含完整七组。

读回完整链路：SQLite 行 → `V1Format.from_columns` `json.loads` → `AgentTemplateConfig` → `AgentTemplateRecord` → protocol Detail/Summary View。**不会读时重新推断能力版本或查目录**。

## 7. 创建 Agent 实例时，模板如何被消费

这一节是「创建模板」与实例存储的边界，页面创建 Agent 的成员展示应以这里为准。

### 7.1 HTTP 与项目记录

- 备份入口：`POST /api/v1/projects/{project_id}/agents`，`AgentCreateRequest` 只含 `expected_revision`、`name`、`template_id`、`revision`、`desired_state`（默认 stopped）、可选 `initial_bindings`。
- 指令 payload：`{project_id, expected_version, agent:{name,template_id,revision,desired_state,initial_bindings}}`；`AgentCreateSpecSchema` 无模型、提示词、能力字段。
- `Projects.create_agent` 在生命周期锁内校验项目/重名/版本，调用 `prepare_agent_assembly(template_id, revision, agent_name, available=未传, initial_bindings=None)`。此处 Subject 默认不传入裁剪后的授权列表，即由后续 Core 启动核定器裁定 grantable；即使如此，Subject 交出的仍是**已渲染的成员定义**而非 ability 包请求。
- 成功后项目库只追加 `AgentRecord`：`agent_id`、`project_id`、`name`、`presentation`（取自模板 metadata）、`origin{template_id,revision}`、`desired_state`、运行状态、时标。模板内容不复制进项目记录；若创建的是 stopped，Subject 随后停止进程但保留已写快照。
- 返回项目版本、`agent_name`、`agent_id`、运行挂起/错误信息。

### 7.2 Subject 渲染：模板申请 → Core 装配输入

`ghrah-subject/src/ghrah/subject/agents/render.py` 与 `creation.py`：

1. `TemplateStore.get_version(template_id, revision)`；不存在/已归档/无授权成员分别转 `CreationError(template_not_found / template_archived / no_granted_members)`。
2. 模型与提示词必须具备：`endpoint_name` 非空且 `system_prompt.strip()` 非空，否则 `assembly_not_ready`。
3. `_config` 把模板七组翻译成 `AgentAssemblyConfig`：模型端点/覆盖、提示词、limits（迭代/超时）、context、permission；`available_members/path_request` 不原样塞进 config，而用于构造 members 和每成员权限。`path_request` 在相应工作区角色根上解析成 allowed/denied 路径，缺角色/越界即失败。
4. 逐个源成员（`available_members[]`）生成 `AgentAssemblyMember`：三段全名、类型 `operation/skill/mcp`、版本、`ability_type`、解析后的权限、两轴默认。示例形态：`{"member":"demo.search.query","type":"operation","version":"1.2.0","ability_type":"external","permissions":{...},"axes":{"visible":true,"available":true}}`。技能也进 `members[]`（`type="skill"`）；源码中有一处注释称技能不进 members，与实际循环矛盾，以实际代码为准。
5. 成员按包派生 `package=namespace+"."+name` 交给 Core 的包请求；`available_members` 是扁平成员数组，内部按包分组只是为了装配授权，不是模板存储结构。
6. 绑定决策：模板成员本身没有保存 axes 或默认别名。`initial_bindings` 省略（`None`）时，全部可用操作/技能都设为绑定；给定时，最终选中成员的全名在集合里才绑定（`ghrah.core` 控制面成员另有固定绑定规则）。`initial_bindings` 含最终不存在的成员报 `invalid_binding`。绑定结果主要写进操作/技能轴的 `bind` 与 `available`，并不从 `available_members` 删除未绑定成员。备份因此没有模板编辑时的「默认是否绑定／默认工具名」字段；v0.3 现已完全移除创建阶段的初始绑定：`agent_create` 的 `abilities` 只接受精确授予引用，模板成员不再保存或传递 `default_binding`，工具别名仅在创建后通过既有的工具绑定管理配置。
7. 产出 `AgentAssemblySpec{name, config, members}` 和 `RenderReport` 等；它才是 Core `agents.create_assembly` 的入参，不是模板 HTTP 的入参。

### 7.3 Core 落库：为什么运行模型不压在 `agent_templates`

`ghrah-core/src/ghrah/core/unit.py:1158` 的 `_handle_create_agent_assembly`：

1. 校验 `AgentAssemblySpec`。空 `agent_id` 是新建；非空是恢复，直接从快照读，不回读 Subject 模板。
2. 新建生成 `agent_id=uuid4().hex`，`resolve_assembly(spec, source, workspace_root)` 将成员引用解析成包内真实定义，`assembly_snapshot_members(resolved)` 得到完整成员快照；把 `agent_id` 补进 resolved config。
3. `_spawn_resolved(resolved)` 启动成功后才写快照；启动失败不落一条虚假的已建实例。
4. `AgentInstanceStore.save(agent_id, name, config=config_to_snapshot(config), members=snapshot_members, surface=..., mcp_refs=..., incarnation_id=启动返回)`。写库位于项目数据目录的 `db/agents.sqlite3`。

运行期实例表（`ghrah-core/src/ghrah/core/agents/instance_store.py`）：

```sql
CREATE TABLE agent_instances (
    agent_id       TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    config         TEXT NOT NULL,
    members        TEXT NOT NULL DEFAULT '[]',
    surface        TEXT,
    mcp_refs       TEXT NOT NULL DEFAULT '[]',
    incarnation_id TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
-- 同库还有 agent_schema_versions(component TEXT PRIMARY KEY, version INTEGER NOT NULL)
```

- 实体 `AgentInstanceRecord(agent_id, name, config: dict, members: list[dict], surface: dict|null, mcp_refs: list[str], incarnation_id, created_at, updated_at)`。
- `config` 存解析后的 `AgentConfig` 投影（端点、提示词、limits/context、permission 等模型配置，包含 agent_id），不是模板七列的副本；`members` 存已解析的成员定义与补全的权限/axes，不是 `available_members` 的薄引用。`mcp_refs` 单独保存服务器引用列表，`surface` 保存交互面配置。
- `save` 是 upsert 且保留原 `created_at`；config/members/surface 用 `json.dumps(ensure_ascii=False, sort_keys=True)`。`set_member_bindings` 只翻转 `members[].axes.bind`（并兼容历史 available 键），不重写模板。
- 恢复/启动从 `store.get(agent_id)` 读取快照，重新解析后 `_spawn_resolved`，成功后刷新 `incarnation_id` 并再次保存；因此停掉 Subject 模板变更或归档，不应改变已建实例的既有定义。

## 8. 对当前改造的直接含义

| 维度 | 当前 v0.3 | 备份 main 目标形态 |
|---|---|---|
| 模板表 | `agent_templates` 身份/归档 + `agent_template_revisions.config` 单列能力维度 | 单表 `agent_templates`，一行一修订，七组配置分列 |
| 成员 | 早期 `TemplateContent.abilities` 曾带 `kind/default_binding`；v0.3 已移除模板与创建请求中的 `default_binding` | `available_members: [{namespace,name,member,type,version,ability_type}]`，三段全名，MCP 可显式标记 |
| 页面数据 | 从 ability 包授权/模板能力轴取 | 从模板修订的 member 数组取；展示成员全名/所属包/类型/版本/默认绑定 |
| 模板校验 | 能力引用形状、默认绑定包/索引合法性、大小上限 | 协议形状 + 持久化 unique/sort、identity/path 规则；成员是否存在留给渲染/授权阶段 |
| Agent 创建参数 | 当前新链路是直接装配成员 | 备份入口只引用 template_id+revision+初始绑定；Subject 渲染，Core 写完整实例快照 |

改造要点（是推论，不是备份已实现的迁移）：

1. 改模板的持久化模型和 wire 请求/详情，不要只把页面列的 `abilities` 改个标题；旧备份的 `kind/default_binding` 到目标 `type/axes` 的语义映射需明确，v0.3 已移除的创建阶段初始绑定不属于模板或创建请求。
2. 备份仍保留 `available_members` 中 `type="mcp"` 的显式类型，但当前新协议已把 MCP 归一操作；若沿用两者要对齐，避免前端展示类型与底层归一冲突。
3. 模板 JSON 的成员是申请，不是有效授权结果；页面「创建 Agent 实例」展示的候选可来自模板成员，最终启动哪些/绑定哪些来自渲染与授权事实，不应把未授权理解成模板写入失败。
4. 恢复历史数据库时，备份明确认为 v1 未发布而直接重建；当前 `debug_v5` 若已有能力版模板数据，是否迁移要单独决策，不能照抄 backup 的 `DROP` 迁移。

## 9. 关键源码索引

| 主题 | 文件（相对备份 main） |
|---|---|
| HTTP、鉴权、错误映射、创建/更新/归档路由 | `ghrah-subject/src/ghrah/subject/units/agent_template_control.py` |
| 请求/详情 wire 模型、AgentCreateRequest | `ghrah-protocol/src/ghrah/protocol/agent_control.py` |
| 持久化实体与规范化校验 | `ghrah-subject/src/ghrah/subject/template_store/models.py` |
| 建表、事务、CAS、引用计数、迁移 | `ghrah-subject/src/ghrah/subject/template_store/store.py` |
| 配置→七 JSON 列及反向解析 | `ghrah-subject/src/ghrah/subject/template_store/formats/v1.py`、`formats/__init__.py` |
| 创建默认值、更新 patch、服务异常 | `ghrah-subject/src/ghrah/subject/template_store/service.py` |
| 模板→Core 装配输入、授权裁剪、默认绑定 | `ghrah-subject/src/ghrah/subject/agents/creation.py`、`render.py` |
| 项目 Agent 记录与创建编排 | `ghrah-subject/src/ghrah/subject/project/models.py`、`entities.py`、`manager.py` |
| Agent 创建 HTTP 与 Project payload | `ghrah-subject/src/ghrah/subject/units/agent_control.py`、`ghrah-protocol/src/ghrah/protocol/payloads/project.py` |
| Core 落实例快照与恢复 | `ghrah-core/src/ghrah/core/unit.py:1158`、`ghrah-core/src/ghrah/core/agents/instance_store.py`、`assembly.py`、`members.py` |
| 当前 v0.3 待改造对象 | `ghrah-subject/src/ghrah_subject/storage.py`、`template_store.py`、`template_models.py` |

本次结论来自源码静态核对；没有改动备份目录，也没有对备份运行测试或读取真实模板数据。数据库 DDL 是源码结构的等价转写，不代表对任一运行实例数据库的检查结果。
