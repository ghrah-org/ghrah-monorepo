"""兼容原有导入路径。"""

import sys

from .communication import service

sys.modules[__name__] = service
