"""兼容原有导入路径。"""

import sys

from .agents import directory

sys.modules[__name__] = directory
