"""发行版交给 Core 的 Workspace 能力定义和登记成员。"""

from hashlib import sha256
from pathlib import Path

from ghrah.ability.records import ToolRef

CONTRACT = "ghrah.subject.workspace-tools/v1"
TARGET = "/scheme/subject/workspace-tools"
WORKSPACE_WRITE_KIND = "workspace_write"
WORKSPACE_SHELL_KIND = "workspace_shell"
READONLY = ("list_directory", "read_file", "search_files")
_VERSION = "0.1.0"
_FS = "ghrah.fs"
WRITE = ToolRef(_FS, _VERSION, "write_file")
SHELL = ToolRef("ghrah.shell", _VERSION, "execute_command")
READS = tuple(ToolRef(_FS, _VERSION, member) for member in READONLY)
APPROVALS = {WRITE: WORKSPACE_WRITE_KIND, SHELL: WORKSPACE_SHELL_KIND}


def workspace_definitions(host: str | None) -> dict:
    """把发行版已核验的 Subject wheel 中的 Ability 定义交给 Core 目录。"""
    if host is None:
        return {}
    packages = []
    for package in (_FS, SHELL.package):
        definition = (
            Path(__file__).parent / "ability_packages" / package.split(".")[1] / "ability.yaml"
        )
        digest = sha256(definition.read_bytes()).hexdigest()
        packages.append(
            {
                "package": package,
                "version": _VERSION,
                "definition": str(definition),
                "digest": f"sha256:{digest}",
                "readonly": [ref.member for ref in READS if ref.package == package],
                "approvals": {
                    ref.member: kind for ref, kind in APPROVALS.items() if ref.package == package
                },
            }
        )
    return {host: {"path": TARGET, "contract": CONTRACT, "packages": packages}}
