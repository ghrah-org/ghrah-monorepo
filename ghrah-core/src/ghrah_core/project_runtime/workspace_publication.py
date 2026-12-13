"""发行版交给 Core 的 Workspace 能力定义和登记成员。"""

from pathlib import Path

from ghrah_core.host_artifacts import host_packages

CONTRACT = "ghrah.subject.workspace-tools/v1"
TARGET = "/scheme/subject/workspace-tools"
WORKSPACE_WRITE_KIND = "workspace_write"
WORKSPACE_SHELL_KIND = "workspace_shell"


def workspace_definitions(host: str | None, root: Path) -> dict:
    """从核定的 Subject 制品读取成员，服务身份和端口由发行版固定。"""
    if host is None:
        return {}
    packages = host_packages(root, allowed=frozenset({"ghrah.fs", "ghrah.shell"}))
    return {host: {"path": TARGET, "contract": CONTRACT, "packages": packages}}
