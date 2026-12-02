# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""Ability 定义的格式、成员键和默认执行约束。"""

import re
from typing import Any

V1_SCHEMA_VERSION = "1"
"""旧定义格式版本：成员写在 ``members.operations`` / ``members.skills`` 两段里。"""

V2_SCHEMA_VERSION = "2"
"""现行定义格式版本：``members`` 是成员记录列表（每项一个 :class:`Member`）。"""

SUPPORTED_SCHEMA_VERSIONS: frozenset[str] = frozenset({V1_SCHEMA_VERSION, V2_SCHEMA_VERSION})
"""解析期接受的格式版本。生成器只写 v2；v1 仅为存量安装根保留只读入口。"""

V1_SEMVER_PATTERN = re.compile(r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")
"""v1 ``identity.version`` 的 SemVer core 三段；每段最多 9 位，无前导零。

它同时是安装路径段，因此不允许前缀、预发布（``-rc.1``）与构建元数据
（``+build``）；需要时以 ``schema_version`` 变更引入。
"""

EMPTY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}
"""没有声明 schema 时的空对象契约（拒绝未知字段）。"""

DEFAULT_EXECUTION: dict[str, Any] = {
    "mode": "request",
    "timeout_ms": 60_000,
    "cancellation": "unsupported",
    "on_revoke": "drain",
    "retry": "never",
}
"""v1 成员未声明 ``execution`` 时的缺省执行约束。"""

DEFINITION_FILE_NAME: str = "ability.yaml"
"""定义面文件名：``<扫描根>/<容器>/ability.yaml``。"""

SKILL_BODY_DIR: str = "skills"
"""skill 正文目录（相对容器根）：``<容器>/skills/<name>/SKILL.md``。"""

SKILL_FILE_NAME: str = "SKILL.md"
"""skill 正文文件名。"""

LOCK_FILE_NAME: str = "ability.lock.yaml"
"""框架生成的登记文件（相对容器根）。

包布局常量统一定义在本模块：``skill_lock``（读写）与 ``skill_fingerprint``
（整树观测时需要排除它自身，避免自我指涉）都从这里取，避免两处各写一份。
"""

_OPERATION_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SKILL_KEY_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_RESOURCE_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
"""资源键由相对路径派生（去后缀、``/`` → ``-``），允许数字开头与点号。"""
