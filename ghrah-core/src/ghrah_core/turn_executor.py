"""兼容原有导入路径。"""

import sys

from .agents import turn_executor

sys.modules[__name__] = turn_executor
