# SPDX-License-Identifier: Apache-2.0
"""从固定的 Observer 版本生成只包含宿主类型的过渡归档。"""

import argparse
import gzip
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

SOURCE = "4e101ec8745728369cdb85a678cd59bad76f6012"


def main() -> None:
    """从提供方提交读取类型和许可证，生成可由 pnpm 安装的包。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    def read(name: str) -> bytes:
        return subprocess.check_output(["git", "show", f"{SOURCE}:{name}"], cwd=args.repository)

    original = json.loads(read("ghrah-observer-web/package.json"))
    metadata = {
        "name": original["name"],
        "version": "0.0.0-4e101ec8",
        "private": True,
        "type": "module",
        "license": "Apache-2.0",
        "exports": {"./host": {"types": "./host-contract.ts"}},
        "gitHead": SOURCE,
    }
    parts = {
        "package.json": json.dumps(metadata, indent=2).encode(),
        "host-contract.ts": read("ghrah-observer-web/src/host-contract.ts"),
        "LICENSE": read("LICENSE"),
    }
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, content in parts.items():
            entry = tarfile.TarInfo("package/" + name)
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))
    blob = gzip.compress(data.getvalue(), mtime=0)
    args.output.write_bytes(blob)
    print(hashlib.sha256(blob).hexdigest())


if __name__ == "__main__":
    main()
