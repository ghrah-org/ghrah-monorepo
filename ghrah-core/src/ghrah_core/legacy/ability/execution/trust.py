"""部署签发的精确执行许可。"""

import re
from dataclasses import dataclass

from ghrah_core.legacy.ability.records import ToolRef
from ghrah_core.legacy.validation import identifier


@dataclass(frozen=True, slots=True)
class ExecutablePin:
    """将本地代码许可固定到已捕获的成员和完整包摘要。"""

    ref: ToolRef
    digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.digest, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", self.digest
        ):
            raise ValueError("执行许可需要完整的 SHA-256 包摘要")


@dataclass(frozen=True, slots=True)
class ScriptPin:
    """将一个声明脚本的执行许可独立绑定到所属 Skill。"""

    skill: ExecutablePin
    script: str

    def __post_init__(self) -> None:
        identifier(self.script, "脚本成员标识")
