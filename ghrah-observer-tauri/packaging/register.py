# SPDX-License-Identifier: Apache-2.0
"""注册仅当前用户可见的应用菜单。"""

import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

root, applications = map(Path, sys.argv[1:])
if any(ord(c) < 32 for c in str(root)):
    sys.exit("安装路径包含控制字符")
command = str(root / "ghrah-desktop").replace("%", "%%")
for char in ("\\", '"', "`", "$"):
    command = command.replace(char, "\\" + char)
command = command.replace("\\", "\\\\")
icon = str(root / "icon.png").replace("\\", "\\\\")
entry = f"""[Desktop Entry]
Type=Application
Name=ghrah Observer Desktop
Name[zh_CN]=ghrah 桌面
Exec="{command}"
Icon={icon}
Categories=Development;
Terminal=false
"""
with NamedTemporaryFile(mode="w", dir=applications, delete=False) as f:
    f.write(entry)
Path(f.name).replace(applications / "org.ghrah.observer.desktop.desktop")
