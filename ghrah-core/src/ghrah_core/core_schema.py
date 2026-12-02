"""兼容原有导入路径。"""

import sys

from .persistence import schema

sys.modules[__name__] = schema
