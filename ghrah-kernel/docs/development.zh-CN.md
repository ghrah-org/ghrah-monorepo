# Kernel 与 SDK 的独立交付

从同一份协议样本分别构建 Python 和 Node 工程。两端可以独立验收。一起交付时，测试还会让安装后的 Node Caller 连接运行中的 Python Kernel，在同一命名空间打开根路径并调用 `inspect`，核对两端读取的结果。

## 准备输入

在 Linux x86_64 上使用 CPython 3.15.2、uv、mei 0.1.0a2、Bubblewrap、Node 26 和 pnpm 12。把 `python3.15` 和 `mei` 加入 PATH。离线缓存需要覆盖 Python 工程的 `uv-build-constraints.txt` 和 `tools/test-linux-x86_64.txt`、Node 的 `pnpm-lock.yaml` 和 TypeScript 5.9.3。首次准备时可在临时环境用 uv 安装两份依赖清单，在独立 Node 工程用 pnpm 安装冻结依赖并在临时消费工程安装 TypeScript。

下列命令在源码仓根目录运行。正式交付用干净的 Git 检出。对未提交的变更试构建时，用 `--development` 标记开发快照。

```sh
mkdir -p dist
uv run --no-project --offline --python 3.15.2 python -I -B \
  ghrah-kernel/tests/_kernel_vectors.py --export dist/kernel-vectors-v1.json
uv run --no-project --offline --python 3.15.2 python -I -B \
  contracts/kernel/deliver.py --vectors dist/kernel-vectors-v1.json \
  --python ghrah-kernel --node ghrah-kernel-node --out dist/kernel-sdk
```

使用新输出路径，已有文件不会被覆盖。可单独传 `--python` 或 `--node`，路径可以指向分别检出的独立工程。这样只验收指定的一端。交付目录包含所选工程的制品、向量包和 `receipt.json`。用回执中的 SHA-256 核对收到的文件。Python 还提供 mei 的 `build.json` 和由 `component.toml` 导出的 `names.toml`。Linux 系统包将该定义安装到 `services/names.toml`。

## 协议样本与兼容范围

向量包是一个 UTF-8 JSON 文件。`schema` 表示归档格式，`version` 表示整套样本版本，`profile` 标识线协议。每个文件保留逻辑名、原始文本与 SHA-256。v1 共 8 个文件、88 个命名帧，包含共享映射与 RPC 的正常、错误和未协商判例。两端按逻辑名排序后，对每行「名称、一个空格、文件摘要、LF」拼接的字节计算总摘要。变更样本须复核兼容性并发布新版本。

交付方从 `contracts/kernel/vectors-v1.json` 指定的原件导出。源码测试默认查找该清单。独立测试将环境变量 `GHRAH_KERNEL_VECTORS` 指向交付文件的绝对路径。显式文件缺失或不兼容时立即失败。运行 `uv run --no-sync pytest contracts/kernel/test_vectors.py` 可对两端同时验证错误版本、重名、缺件、内容损坏和混用样本。

| 能力 | Python Kernel 与 SDK 0.1.0a0 | Node SDK 0.1.0-alpha.0 |
| --- | --- | --- |
| mechanism-e1 帧与普通内联 RPC | 编解码、真实调用 | 编解码、Caller 调用，Provider 端口测试 |
| shared_mapping v1 | Linux 上协商并交接共享映射 | 校验帧与契约，未启用共享映射传输 |
| rpc_payload v1 | 校验协商、正文引用和错误样本 | 校验引用，拒绝未协商的请求和结果 |
| 类型 | wheel 保留 Python 源码内类型标注 | ESM 根入口随 tgz 提供 TypeScript 声明 |

以上联合验收覆盖 Linux x86_64 上的 Python 实现。其他内核后端和原生平台需要独立验收。Node 包通过本地 tgz 安装，保留私有包设置。

## 相关文档

- [Kernel 简介](../README.zh-CN.md)

## Linux 原生内核进程对照

在含 Kernel、协议和管理器测试工程的检出中运行。接收方从独立受信批次取得回执摘要。程序和原始回执可以来自同一归档，禁止从待验归档自行推导受信值。程序文件名为 `ghrah-kernel-rs`，须保留回执指定的执行权限。每次指定不存在的输出目录。

```sh
uv run --locked python -B ghrah-kernel/tests/kernel_parity.py \
  --rust-binary "$BATCH/ghrah-kernel-rs" --rust-receipt "$BATCH/receipt.json" \
  --rust-receipt-sha256 "$RECEIPT_SHA256" --out "$OUT"
```

程序不依赖 Cargo 或原生源码。退出码 0 表示通过，1 表示仍有差异，2 表示输入、基线或执行无效。检查 `inputs.json`、`summary.json` 和两端独立的 `*-observations.json`。外部候选只用于测试，不参与安装和生产引导。
