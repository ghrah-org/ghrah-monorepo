"""兼容原有导入路径。"""

import sys

from .communication import records

sys.modules[__name__] = records
