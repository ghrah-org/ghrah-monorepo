"""兼容原有导入路径。"""

import sys

from .chat import store

sys.modules[__name__] = store
