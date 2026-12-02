"""兼容原有导入路径。"""

import sys

from .communication import queries

sys.modules[__name__] = queries
