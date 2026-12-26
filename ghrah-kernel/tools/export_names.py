# SPDX-License-Identifier: Apache-2.0
"""从 Kernel 自有的提供方声明导出兼容既有安装包的服务定义。"""

import json
import tomllib
from pathlib import Path


def render(component: dict) -> str:
    """保持已交付的 names 服务字段、动作顺序和文件格式。"""
    provider = component["providers"]["names"]
    scheme = provider["schemes"]["ns"]
    actions = ", ".join(json.dumps(action) for action in scheme["actions"])
    return f"""kind = "service"
schema = 2
id = "names"
provider = {json.dumps(provider["provider"])}
service_kind = {json.dumps(provider["kind"])}

[entry]
artifact = "wheel"
loader.id = "python-module"
loader.schema = 1
loader.options.module = {json.dumps(provider["module"])}

[schemes.ns]
contract = {json.dumps(scheme["contract"])}
actions = [
    {actions},
]
"""


if __name__ == "__main__":
    component = tomllib.loads(Path("component.toml").read_text(encoding="utf-8"))
    with Path("names.toml").open("xb") as output:
        output.write(render(component).encode())
