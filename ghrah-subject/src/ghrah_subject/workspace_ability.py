"""Subject 持有的 Workspace 能力与执行契约。"""

from ghrah.legacy.ability.records import ToolRef

from .ability_hosts import CONTRACT as CONTRACT

READONLY = ("list_directory", "read_file", "search_files")
_VERSION = "0.1.0"
_FS = "ghrah.fs"
WRITE = ToolRef(_FS, _VERSION, "write_file")
REQUEST_WRITE = ToolRef(_FS, "0.3.0", "write_file")
SHELL = ToolRef("ghrah.shell", _VERSION, "execute_command")
PAGED_READS = tuple(ToolRef(_FS, "0.2.0", member) for member in ("read_file", "search_files"))
READS = tuple(ToolRef(_FS, _VERSION, member) for member in READONLY) + PAGED_READS
