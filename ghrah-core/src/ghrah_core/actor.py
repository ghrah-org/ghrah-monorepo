"""兼容原有导入路径。"""

import sys

from .chat import actor

sys.modules[__name__] = actor
