# SPDX-License-Identifier: Apache-2.0
"""导出管理器的离线契约，按接收仓逐文件比对并生成差异清单。"""

import argparse
import hashlib
import json
from pathlib import Path

from ghrah_service_manager import service_contract as contract

TYPES = "schemas/toml-types-v1.json"


def _outputs(source: Path, digest: str) -> dict[str, str]:
    pin = (
        "# SPDX-License-Identifier: Apache-2.0\n"
        "# 由服务管理器 export_service_contract.py 生成，请勿手改。\n"
        f"SCHEMA_VERSION = {contract.SCHEMA_VERSION}\n"
        f'SHA256 = "{digest}"\n'
    )
    outputs = {
        "mei/src/mei/_service_pin.py": pin,
        "ghrah-toolchain/src/ghrah_toolchain/_service_pin.py": pin,
    }
    for name in (*contract.CONTRACT_FILES, "package_runtime.py"):
        outputs[f"mei/src/mei/{name}"] = (source / name).read_text(encoding="utf-8")
    return outputs


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def main() -> int:
    """默认只读。可单独导出，也可在核对两侧后将差异记录在输出目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mei", type=Path, help="mei 仓库根目录")
    parser.add_argument("--toolchain", type=Path, help="工具链仓库根目录")
    parser.add_argument("--out", type=Path, help="将发布副本和清单写入新目录")
    parser.add_argument("--write", action="store_true", help="显式更新下游副本")
    args = parser.parse_args()
    if bool(args.mei) != bool(args.toolchain) or not (args.mei or args.out):
        parser.error("请成对指定 --mei 和 --toolchain，或使用 --out 独立导出")
    if args.write and (args.out or not args.mei):
        parser.error("--write 只接受两个下游目录")
    source = Path(__file__).resolve().parents[1] / "src/ghrah_service_manager"
    installed = Path(contract.__file__).resolve().parent
    if installed != source and any(
        (installed / name).read_bytes() != (source / name).read_bytes()
        for name in (*contract.CONTRACT_FILES, "package_runtime.py")
    ):
        parser.error("已安装规则与当前工作树不一致")
    digest = contract.contract_digest(source)
    outputs = _outputs(source, digest)
    changes = {}
    if args.mei:
        roots = {"mei": args.mei, "ghrah-toolchain": args.toolchain}
        if not all(
            (root / "src" / name.replace("-", "_") / "service.py").is_file()
            for name, root in roots.items()
        ):
            parser.error("请指定有效的 mei 和工具链仓库")
        for name, content in outputs.items():
            repo, relative = name.split("/", 1)
            path = roots[repo] / relative
            current = path.read_text(encoding="utf-8") if path.is_file() else None
            if current != content:
                changes[name] = _sha(current) if current is not None else None
        if args.write:
            if f"mei/src/mei/{TYPES}" in changes:
                parser.error("基础类型版本不一致，请先核对三类声明的兼容性")
            for name in changes:
                repo, relative = name.split("/", 1)
                (roots[repo] / relative).write_text(outputs[name], encoding="utf-8", newline="\n")
            changes.clear()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        for name, content in outputs.items():
            path = args.out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
        manifest = {
            "schema": 1,
            "service_schema": contract.SCHEMA_VERSION,
            "contract_sha256": digest,
            "files": {name: _sha(value) for name, value in outputs.items()},
            "compare_only": [f"mei/src/mei/{TYPES}"],
            "downstream_differences": changes if args.mei else None,
        }
        (args.out / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
    if changes:
        parser.error("离线契约或固定摘要不一致 " + ", ".join(changes))
    print("服务契约", contract.SCHEMA_VERSION, digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
