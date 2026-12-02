"""兼容原有导入路径。"""

import sys

from .ability import records

sys.modules[__name__] = records
