# SPDX-License-Identifier: Apache-2.0
"""核对上游包确实由本次发行版构建交付。"""

import json
import os
import sys
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile


def main() -> None:
    """校验依赖索引及其中 wheel 的原生包身份。"""
    index = json.loads(Path(os.environ["GHRAH_BUILD_INPUTS"]).read_text(encoding="utf-8"))
    if index.keys() != set(sys.argv[1:]):
        raise SystemExit("上游组件与构建声明不一致")
    for name, artifacts in sorted(index.items()):
        with ZipFile(artifacts["wheel"]) as wheel:
            member = next(path for path in wheel.namelist() if path.endswith(".dist-info/METADATA"))
            metadata = BytesParser().parsebytes(wheel.read(member))
            if metadata["Name"].lower().replace("_", "-") != name:
                raise SystemExit(f"上游 wheel 与组件 {name} 不一致")


if __name__ == "__main__":
    main()
