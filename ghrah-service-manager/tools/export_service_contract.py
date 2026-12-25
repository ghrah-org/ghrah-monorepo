# SPDX-License-Identifier: Apache-2.0
"""导出或比对管理器的离线契约及下游固定摘要。"""

import argparse
from pathlib import Path

from ghrah_service_manager import service_contract as contract


def main() -> int:
    """默认只读检查，显式指定 --write 才更新下游发布副本。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mei", type=Path, required=True, help="mei 仓库根目录")
    parser.add_argument("--toolchain", type=Path, required=True, help="工具链仓库根目录")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1] / "src/ghrah_service_manager"
    if Path(contract.__file__).resolve().parent != source:
        parser.error("请使用当前工作树的管理器开发环境")
    mei = args.mei / "src/mei"
    tools = args.toolchain / "src/ghrah_toolchain"
    if not all((directory / "service.py").is_file() for directory in (mei, tools)):
        parser.error("请指定有效的 mei 和工具链仓库")
    digest = contract.contract_digest(source)
    pin = (
        "# SPDX-License-Identifier: Apache-2.0\n"
        "# 由服务管理器 export_service_contract.py 生成，请勿手改。\n"
        f"SCHEMA_VERSION = {contract.SCHEMA_VERSION}\n"
        f'SHA256 = "{digest}"\n'
    )
    outputs = {directory / "_service_pin.py": pin for directory in (mei, tools)}
    # 运行代规则独立发布，旧服务定义的离线摘要保持不变。
    outputs[mei / "package_runtime.py"] = (source / "package_runtime.py").read_text(
        encoding="utf-8"
    )
    for name in contract.CONTRACT_FILES:
        content = (source / name).read_text(encoding="utf-8")
        if name == "schemas/toml-types-v1.json":
            # 与组件和发行版共用的基础类型必须先共同确认，禁止随服务导出覆盖。
            if (mei / name).read_text(encoding="utf-8") != content:
                parser.error("基础类型版本不一致，请先核对三类声明的兼容性")
            continue
        outputs[mei / name] = content
    stale = []
    for path, content in outputs.items():
        if path.exists() and path.read_text(encoding="utf-8") == content:
            continue
        if args.write:
            path.write_text(content, encoding="utf-8", newline="\n")
        else:
            stale.append(str(path))
    if stale:
        parser.error("离线契约或固定摘要不一致 " + ", ".join(stale))
    print("服务契约", contract.SCHEMA_VERSION, digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
