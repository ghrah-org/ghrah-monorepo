# Service Manager 独立交付和启动输入 v1

管理器由自己的 mei 配方构建。当前目标为 Linux x86_64，系统包 0.1.0-alpha.0 修订 6 要求 Kernel 0.1.0-alpha.0 修订 4。两者的 Python wheel 均为 0.1.0a0，使用 CPython 3.15.2。配对依据是系统包修订和回执内的文件摘要，仅凭 wheel 文件名无法区分旧组合。

## 离线构建

在只检出本工程的干净 Git 目录执行下列命令。`KERNEL` 指向含回执、wheel 和系统包的 Kernel 交付目录。`WHEELS` 指向本地 Python 依赖目录。将 uv、python3.15、mei 和 Bubblewrap 加入 PATH。预先准备 `uv-build-constraints.txt` 与 `tools/test-linux-x86_64.txt` 所列的离线依赖和构建缓存。

```sh
uv run --no-project --offline --python 3.15.2 python -I -B tools/deliver.py \
  --kernel "$KERNEL" --wheelhouse "$WHEELS" --out "$OUTPUT"
```

输出使用新目录。脚本接受已锁定的 Kernel 仅 Python 回执或联合回执，核对两份制品，构建系统包，在空环境安装两个 wheel 并执行服务预检、启动输入和逐文件验证。全部通过后才公布 `receipt.json`、mei 的 `build.json`、系统包、wheel、`inputs/` 和 `rules/`。未提交试构建须加 `--development`。

提供 `--mei "$MEI" --toolchain "$TOOLCHAIN"` 可同时只读核对两个下游仓。单独复核可以在已安装管理器 wheel 的环境运行下列命令。

```sh
python -I tools/export_service_contract.py --mei "$MEI" --toolchain "$TOOLCHAIN" --out "$RULES"
```

`manifest.json` 记录服务契约版本、规范化换行后的联合摘要、每个文件的摘要和下游差异。运行代校验规则单独计入文件表。下游差异为 null 表示未比较，为空对象表示已比较且一致。若有差异，独立导出命令保留清单并返回非零状态。共享的 TOML 基础类型只比对，禁止用导出覆盖。

## 配置归属与声明

[服务声明规范](service-manifest.md)的 `config.defaults_artifact` 可引用同包的 `toml-defaults` 制品。仅允许 `ghrah-subject` 的 `subject` 服务定义通过该制品申请环境键，见[完整声明样本](../tests/fixtures/launch-defaults-v1.toml)。以下声明只申请日志级别。

```toml
[launch_inputs]
schema = 1
environment = ["GHRAH_SUBJECT_LOG_LEVEL"]
```

装配器先核验定义、制品归属、路径及内容，再取出声明。在服务配置校验之前移除该声明。发行版设置和投影都不能写入 `launch_inputs`。未知版本、重复或越权的键、多个接收方、接收方与开机或项目管理策略不符均拒绝。旧键没有申请时只记录键名。

接收方在进程环境中取得已授权且实际提供的原始字符串。在服务配置的 `launch_inputs` 中取得以下元数据。

| 字段 | 含义 |
| --- | --- |
| `schema` | 整数 1 |
| `environment` | 按声明顺序列出实际收到的键名，值只通过进程环境传递 |
| `base_dir` | Init 装配时的绝对工作目录，旧相对路径以此为基准 |
| `manifest` | 当前运行描述的绝对路径 |
| `init_protected` | 应由应用纳入保护范围的 Init 路径列表 |
| `intent_dir` | 仅项目工作进程策略启用时提供。由 Init 解析并核对旧意图库位置 |

实例路径投影仍以选定的实例根或数据根为基准。启用项目工作进程策略时须显式提供管理服务的 `data_dir` 供旧意图库检查。正式运行描述的意图目录默认取数据根下的 `init`。应用负责解释用户目录、数据库与项目根、日志级别、路径冲突和旧数据，按[兼容样本](../tests/fixtures/launch-cases-v1.json)验证。样本的 `expected` 路径相对于 `base_dir`，`error` 是应用必须拒绝的情形。其他服务所需的共享路径应通过各自授权的投影声明，管理器不会按工作进程模块名复制业务设置。

## 兼容与切回

独立配方只收录 `src/ghrah_service_manager/`。工作区的旧组合另有 `ghrah_service_manager_legacy`，仅供未声明新输入的旧入口使用。新声明出错不会退回旧解释器。独立 wheel 缺少旧适配器时明确拒绝旧入口。应用完成旧配置回读和跨服务联验前，继续为完整发行版锁定旧组合。回退时一并恢复配套的管理器、mei 和工具链，保留实例数据及配置。
